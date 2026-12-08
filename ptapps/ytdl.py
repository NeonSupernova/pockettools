"""Downloader: a yt-dlp front end (see README for the user-facing tour).

Paste a link; options appear once yt-dlp has read the page; download; the iOS
"Save to…" sheet asks where it goes. Profiles and site rules are data, in
ytdl_sites.toml (overridable via data/ytdl/sites.toml).

No ffmpeg on iOS, so nothing is merged or re-encoded: video prefers formats
that already carry sound, tags go in with mutagen, and audio m4a is remuxed
in pure Python (ptlib/mp4edit.py) for the DASH fixup, chapters and .m4b.
yt-dlp, mutagen and (on Python 3.10) tomli install from PyPI via
ptlib/pydeps.py. YouTube may offer fewer formats without a JS runtime.
"""
import os
import re
import shutil
import sys
import threading
import time
import html
import urllib.error
import urllib.parse
import urllib.request

import ui
import console
import dialogs
import clipboard
from objc_util import on_main_thread

from ptlib import theme, storage, log, pydeps, mediatags, mp4edit

_log = log.get('ytdl')
TITLE = 'Downloader'
APP = 'ytdl'
URL_RE = re.compile(r'https?://\S+', re.I)


# ---- pure helpers (testable without yt-dlp) ----
def _size(f, duration):
    s = f.get('filesize') or f.get('filesize_approx')
    if not s and f.get('tbr') and duration:
        s = f['tbr'] * 1000 / 8.0 * duration
    return s


def human_size(n):
    if not n:
        return '?'
    for unit in ('B', 'KB', 'MB', 'GB'):
        if n < 1024 or unit == 'GB':
            return ('%.0f %s' if unit in ('B', 'KB') else '%.1f %s') % (n, unit)
        n /= 1024.0


def human_time(s):
    if not s:
        return ''
    s = int(s)
    h, m = divmod(s, 3600)
    m, s = divmod(m, 60)
    return '%d:%02d:%02d' % (h, m, s) if h else '%d:%02d' % (m, s)


def _codec(c):
    return None if c in (None, 'none') else c.split('.')[0]


def classify(f):
    """'muxed' (video+audio), 'video' (video only), 'audio' (audio only), or None (skip)."""
    v, a = f.get('vcodec'), f.get('acodec')
    if f.get('format_note') == 'storyboard' or (f.get('ext') in ('mhtml',)):
        return None
    if v == 'none' and a == 'none':
        return None
    if v == 'none':
        return 'audio'
    if a == 'none':
        return 'video'
    if v is None and a is None and f.get('ext') in ('m4a', 'mp3', 'opus', 'ogg', 'aac', 'flac', 'wav'):
        return 'audio'
    return 'muxed'  # both present, or unknown (single-file sites usually serve muxed)


def split_formats(info):
    """info dict -> (video options, audio options), best first. Each option is a dict with
    id, label, ext, kind, size, taggable, hls."""
    dur = info.get('duration')
    fmts = info.get('formats') or [dict(info, format_id=info.get('format_id') or 'best')]
    video, audio = [], []
    for f in fmts:
        kind = classify(f)
        if kind is None or not f.get('format_id'):
            continue
        ext = f.get('ext') or '?'
        hls = 'm3u8' in (f.get('protocol') or '')
        size = _size(f, dur)
        o = {'id': str(f['format_id']), 'ext': ext, 'kind': kind, 'size': size, 'hls': hls,
             'taggable': mediatags.supported(ext) and not hls, 'height': f.get('height') or 0,
             'abr': f.get('abr') or f.get('tbr') or 0, 'tbr': f.get('tbr') or 0,
             'lang': f.get('language') if kind != 'video' else None,  # audio track language
             'lang_pref': f.get('language_preference') or 0}       # yt-dlp: 10 original, 5 default
        if kind == 'audio':
            bits = [ext, _codec(f.get('acodec')), '%d kbps' % o['abr'] if o['abr'] else None]
        else:
            res = '%dp' % o['height'] if o['height'] else (f.get('format_note') or f.get('resolution') or 'video')
            fps = f.get('fps')
            bits = [res + ('%d' % fps if fps and fps > 30 else ''), ext,
                    '/'.join(x for x in (_codec(f.get('vcodec')), _codec(f.get('acodec'))) if x) or None]
        if size:
            bits.append(human_size(size))
        if hls:
            bits.append('HLS')
        if kind == 'video':
            bits.append('⚠ no audio')
        o['label'] = ' · '.join(b for b in bits if b)
        (audio if kind == 'audio' else video).append(o)
    video.sort(key=lambda o: (o['kind'] != 'muxed', o['hls'], -o['height'], -o['tbr']))
    audio.sort(key=lambda o: (o['hls'], -o['abr'], o['ext'] != 'm4a'))
    return video, audio


def default_choice(options, mode):
    if not options:
        return None
    if mode == 'audio':  # best audio that can carry tags/chapters (m4a), else best of all
        tagg = [o for o in options if o['ext'] == 'm4a' and not o['hls']]
        if tagg:
            return max(tagg, key=lambda o: o['abr'])
        return options[0]
    muxed = [o for o in options if o['kind'] == 'muxed']
    for o in muxed:
        if o['ext'] == 'mp4' and not o['hls']:
            return o
    return (muxed or options)[0]


LANG_NAMES = {
    'ar': 'Arabic', 'bn': 'Bengali', 'cs': 'Czech', 'da': 'Danish', 'de': 'German', 'el': 'Greek',
    'en': 'English', 'es': 'Spanish', 'fa': 'Persian', 'fi': 'Finnish', 'fr': 'French', 'he': 'Hebrew',
    'hi': 'Hindi', 'hu': 'Hungarian', 'id': 'Indonesian', 'it': 'Italian', 'ja': 'Japanese', 'ko': 'Korean',
    'ml': 'Malayalam', 'nl': 'Dutch', 'no': 'Norwegian', 'pl': 'Polish', 'pt': 'Portuguese', 'ro': 'Romanian',
    'ru': 'Russian', 'sv': 'Swedish', 'ta': 'Tamil', 'te': 'Telugu', 'th': 'Thai', 'tr': 'Turkish',
    'uk': 'Ukrainian', 'ur': 'Urdu', 'vi': 'Vietnamese', 'zh': 'Chinese',
}


def lang_label(code, pref=0):
    """'es-US' -> 'Spanish (es-US)', plus original / YouTube-default / descriptive markers."""
    parts = code.split('-')
    base = LANG_NAMES.get(parts[0].lower(), parts[0])
    region = [x for x in parts[1:] if x != 'desc']
    name = '%s (%s)' % (base, code.replace('-desc', '')) if region else base
    if 'desc' in parts:
        name += ' · audio description'
    if pref >= 10:
        name += ' · original'
    elif pref >= 5:
        name += ' · YouTube default'
    return name


def languages(video, audio):
    """[(code, label, preference)] of the page's audio languages, original first."""
    best = {}
    for o in video + audio:
        if o.get('lang'):
            best[o['lang']] = max(best.get(o['lang'], -99), o['lang_pref'])
    return sorted(((c, lang_label(c, p), p) for c, p in best.items()), key=lambda t: (-t[2], t[1]))


def lang_filter(options, code):
    """Formats carrying that audio language (silent video and untagged formats always pass)."""
    return [o for o in options if not code or not o.get('lang') or o['lang'] == code]


def pick_language(langs, wanted):
    """wanted: 'original', a code like 'es' / 'es-US', or None. Falls back to the original."""
    if not langs:
        return None
    w = (wanted or 'original').lower()
    if w != 'original':
        for match in (lambda c: c.lower() == w,
                      lambda c: c.split('-')[0].lower() == w.split('-')[0] and 'desc' not in c):
            hit = [t for t in langs if match(t[0])]
            if hit:
                return hit[0][0]
    return next((t[0] for t in langs if t[2] >= 10), langs[0][0])


# ---- settings (ytdl_sites.toml) ----
SITES_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'ytdl_sites.toml')
SITES_URL = 'https://raw.githubusercontent.com/NeonSupernova/pockettools/main/ptapps/ytdl_sites.toml'


def load_settings():
    """ytdl_sites.toml, overlaid with data/ytdl/sites.toml if present."""
    try:
        import tomllib  # Python 3.11+
    except ImportError:
        pydeps.ensure('tomli')  # the same parser, packaged for 3.10
        import tomli as tomllib
    if not os.path.exists(SITES_FILE):  # installed by an updater that skipped .toml files
        with open(SITES_FILE, 'wb') as f:
            f.write(pydeps.fetch(SITES_URL))
    with open(SITES_FILE, 'rb') as f:
        cfg = tomllib.load(f)
    user = os.path.join(storage.BASE, APP, 'sites.toml')
    mine = tomllib.load(open(user, 'rb')) if os.path.exists(user) else {}
    cfg['site'] = mine.pop('site', []) + cfg.get('site', [])
    for sect in ('profiles', 'detect'):
        for name, vals in mine.pop(sect, {}).items():
            cfg.setdefault(sect, {}).setdefault(name, {}).update(vals)
    cfg.update(mine)
    for prof in cfg['profiles'].values():
        prof['fields'] = [f for f in prof.get('fields', []) if f.get('key') in mediatags.FIELDS]
    return cfg


def _host(url):
    m = re.match(r'https?://([^/:?#]+)', url or '', re.I)
    return m.group(1).lower() if m else ''


def site_rules(cfg, url):
    h = _host(url)
    return [r for r in cfg.get('site', []) if any(h == d or h.endswith('.' + d) for d in r.get('host', []))]


def site_opts(cfg, url):
    return dict(kv for r in site_rules(cfg, url) for kv in r.get('ytdlp', {}).items())


BROWSER_UAS = (  # tried in order when following short links
    'Mozilla/5.0 (iPhone; CPU iPhone OS 18_1 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) '
    'Version/18.1 Mobile/15E148 Safari/604.1',
    'facebookexternalhit/1.1 (+http://www.facebook.com/externalhit_uatext.php)',  # gets og: tags, no login wall
)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None  # surface each 3xx so its Location can be inspected


def _peek(url, ua):
    """(redirect target or None, page text or '') for one request, redirects not followed."""
    req = urllib.request.Request(url, headers={'User-Agent': ua, 'Accept': 'text/html,*/*',
                                               'Accept-Language': 'en-US,en;q=0.9'})
    try:
        with urllib.request.build_opener(_NoRedirect).open(req, timeout=15) as r:
            return None, r.read(768 * 1024).decode('utf-8', 'replace')
    except urllib.error.HTTPError as e:
        loc = e.headers.get('Location')
        return (urllib.parse.urljoin(url, loc) if loc else None), ''


def resolve_link(cfg, url):
    """Turn a share/short link into the page URL yt-dlp understands, per [[site]] `resolve`
    rules: follow redirects one by one, unwrap login?next=..., or read og:url/canonical.
    Returns url unchanged when no rule applies or nothing better is found."""
    rule = next((r for r in site_rules(cfg, url) if r.get('resolve') and re.search(r['resolve'], url)), None)
    if rule is None:
        return url
    good = re.compile(rule.get('target', '.'))
    for ua in BROWSER_UAS:
        cur, seen = url, set()
        for _ in range(8):
            if cur in seen:
                break
            seen.add(cur)
            try:
                loc, page = _peek(cur, ua)
            except Exception as e:
                _log.info('resolve %s: %s', cur, e)
                break
            if loc:
                nxt = urllib.parse.parse_qs(urllib.parse.urlparse(loc).query).get('next', [''])[0]
                if nxt.startswith('http'):
                    loc = nxt  # login wall: the page it wanted to show
                _log.info('resolve: %s -> %s', cur[:90], loc[:120])
                if good.search(loc):
                    return loc
                cur = loc
                continue
            for pat in (r'<meta[^>]+property=["\']og:url["\'][^>]+content=["\']([^"\']+)',
                        r'<link[^>]+rel=["\']canonical["\'][^>]+href=["\']([^"\']+)'):
                m = re.search(pat, page)
                if m and good.search(html.unescape(m.group(1))):
                    _log.info('resolve: %s page names %s', cur[:90], m.group(1)[:120])
                    return html.unescape(m.group(1))
            break
    _log.info('resolve: no better URL found for %s', url)
    return url


def detect_profile(cfg, info, url=''):
    """(profile, reason): site rules first, then [detect.<profile>] checks in file order."""
    url = url or info.get('webpage_url') or ''
    for r in site_rules(cfg, url):
        if r.get('profile') in cfg['profiles']:
            return r['profile'], '%s link' % _host(url)
    text = ' '.join([str(info.get(k) or '') for k in ('title', 'description', 'album')] + (info.get('tags') or []))
    dur, n = info.get('duration') or 0, len(info.get('chapters') or [])
    for name, rule in cfg.get('detect', {}).items():
        if name not in cfg['profiles']:
            continue
        if rule.get('words') and re.search(r'\b(%s)\b' % rule['words'], text, re.I):
            return name, 'title/description says %s' % name
        if 'min_minutes' in rule and dur >= rule['min_minutes'] * 60 and n >= rule.get('min_chapters', 0):
            return name, 'long and chaptered (%s, %d chapters)' % (human_time(dur), n)
        if rule.get('needs') and all(any(info.get(k) for k in need.split('|')) for need in rule['needs']):
            return name, 'page has %s data' % '/'.join(x.split('|')[0] for x in rule['needs'])
    return cfg.get('default_profile', 'video'), None


def field_value(page, spec):
    """One [profiles.*] field: first usable page key in `from`, or a fixed `value`."""
    if 'value' in spec:
        return str(spec['value'])
    for k in spec.get('from', []):
        v = page.get(k)
        if isinstance(v, (list, tuple)):
            v = v[:1] if spec.get('first') else v
            v = ', '.join(str(x) for x in v if x)
        v = str(v or '')
        m = re.search(spec['pattern'], v, re.I) if spec.get('pattern') else None
        v = m.group(1) if m else ('' if spec.get('pattern') else v)
        if spec.get('strip'):
            v = re.sub(spec['strip'], ' ', v, flags=re.I).strip(' -|') or v
        v = v.strip()[:spec.get('max', 1000)]
        if v:
            return v
    return ''


def default_meta(info, prof):
    year = info.get('release_year') or (info.get('release_date') or info.get('upload_date') or '')[:4]
    page = dict(info, _year=str(year or ''), _url=info.get('webpage_url') or info.get('original_url') or '')
    return dict((f['key'], field_value(page, f)) for f in prof['fields'])


def default_name(meta, prof):
    import collections
    name = prof.get('name', '{title}').format_map(collections.defaultdict(str, meta))
    return safe_name(name.strip(' -') or meta.get('title') or '')


def chapter_lines(chapters):
    return ['%s  %s' % (human_time(c.get('start_time') or 0) or '0:00', c.get('title') or '') for c in chapters or []]


def safe_name(s, limit=120):
    s = re.sub(r'[\\/:*?"<>|\x00-\x1f]+', ' ', s or '').strip().strip('.')
    s = re.sub(r'\s+', ' ', s)
    return (s[:limit].rstrip() or 'download')


def best_thumb(info):
    """Prefer a large JPEG/PNG thumbnail (taggable as cover art without conversion)."""
    thumbs = [t for t in (info.get('thumbnails') or []) if t.get('url')]
    if not thumbs:
        return info.get('thumbnail')

    def score(t):
        u = t['url'].split('?')[0].lower()
        jpg = u.endswith(('.jpg', '.jpeg', '.png'))
        return (jpg, (t.get('width') or 0) * (t.get('height') or 0), t.get('preference') or 0)
    return max(thumbs, key=score)['url']


# ---- yt-dlp glue ----
def on_ios():
    import platform
    return sys.platform == 'ios' or platform.machine().startswith(('iPhone', 'iPad', 'iPod'))


def no_subprocesses():
    """iOS can't start processes, and Pythonista's subprocess says so with an exception
    yt-dlp doesn't expect (it only treats OSError as "program not installed"). yt-dlp
    probes for ffmpeg (default format choice) and deno/node (YouTube) even when just
    reading a page, so every link failed with "Subprocesses are not supported on ios".

    Make process starts fail as FileNotFoundError instead: yt-dlp then concludes
    ffmpeg / JS runtimes are simply absent and carries on. All of yt-dlp's process
    starts go through yt_dlp.utils.Popen, a subclass of subprocess.Popen; patch both
    so this works whether or not yt-dlp is already imported. Idempotent."""
    import errno
    import subprocess

    def refuse(self, args=None, *a, **k):
        prog = args[0] if isinstance(args, (list, tuple)) and args else args
        raise FileNotFoundError(errno.ENOENT, 'iOS cannot run external programs', str(prog))

    if not getattr(subprocess.Popen, '_pt_no_spawn', False):
        base = subprocess.Popen
        subprocess.Popen = type('Popen', (base,), {'__init__': refuse, '_pt_no_spawn': True,
                                                   '__del__': lambda self: None})
    yu = sys.modules.get('yt_dlp.utils._utils')
    if yu is not None and not getattr(yu.Popen, '_pt_no_spawn', False):
        yu.Popen.__init__ = refuse
        yu.Popen.__del__ = lambda self: None
        yu.Popen._pt_no_spawn = True


class _YLog(object):
    def debug(self, msg):
        if not msg.startswith('[debug] '):
            _log.debug(msg)

    def info(self, msg):
        _log.info(msg)

    def warning(self, msg):
        _log.warning('yt-dlp: %s', msg)

    def error(self, msg):
        _log.warning('yt-dlp error: %s', msg)  # surfaced to the user by the caller


class Cancelled(Exception):
    pass


def _dir(*parts):
    d = os.path.join(storage.BASE, APP, *parts)
    os.makedirs(d, exist_ok=True)
    return d


def base_opts():
    return {'quiet': True, 'no_warnings': False, 'noplaylist': True, 'logger': _YLog(),
            'socket_timeout': 20, 'cachedir': _dir('cache'), 'fixup': 'never',
            'retries': 3, 'fragment_retries': 5, 'noprogress': True}


def _clean_error(e):
    msg = str(e)
    msg = re.sub(r'\x1b\[[0-9;]*m', '', msg)
    msg = re.split(r';? ?please report this issue|\(caused by |; please report|Confirm you are on the latest', msg)[0]
    return msg.replace('ERROR: ', '').strip().rstrip(';').strip()


# ---- UI ----
class _UrlDelegate(object):
    def __init__(self, owner):
        self.owner = owner

    def textfield_did_change(self, tf):
        self.owner.url_changed()

    def textfield_should_return(self, tf):
        tf.end_editing()
        self.owner.fetch(force=True)
        return True


@log.instrument
class DownloaderView(ui.View):
    def __init__(self):
        super().__init__()
        self.background_color = theme.BG
        self.info = None
        self.fetched_url = None
        self.page_url = None      # fetched_url after following share/short links
        self.video, self.audio = [], []
        self.choice = {'video': None, 'audio': None}
        self.thumb_bytes = None
        self.busy = None          # 'install' | 'fetch' | 'download'
        self.cancel = False
        self.last_file = None
        self.timer = None
        self.ytdlp_version = None
        self._last_progress = 0

        # url row (always visible)
        self.url = ui.TextField()
        self.url.placeholder = 'Paste a video or audio link'
        self.url.keyboard_type = ui.KEYBOARD_URL
        self.url.autocapitalization_type = ui.AUTOCAPITALIZE_NONE
        self.url.autocorrection_type = False
        self.url.clear_button_mode = 'while_editing'
        self.url.delegate = _UrlDelegate(self)
        self._style_field(self.url)
        self.paste_btn = theme.button('Paste', self.on_paste, size=15, bg=theme.PANEL_HI, fg=theme.AMBER)
        self.status = theme.label('', 13, theme.MUTED, align=ui.ALIGN_LEFT, lines=3)
        for v in (self.url, self.paste_btn, self.status):
            self.add_subview(v)

        # options (shown after a link is read)
        self.scroll = ui.ScrollView()
        self.scroll.background_color = theme.BG
        self.add_subview(self.scroll)
        sv = self.scroll
        self.thumb = ui.ImageView()
        self.thumb.content_mode = ui.CONTENT_SCALE_ASPECT_FILL
        self.thumb.background_color = theme.PANEL
        self.thumb.corner_radius = 8
        self.thumb.clips_to_bounds = True
        self.title_lbl = theme.label('', 15, theme.TEXT, bold=True, align=ui.ALIGN_LEFT, lines=2)
        self.sub_lbl = theme.label('', 12, theme.MUTED, align=ui.ALIGN_LEFT, lines=2)
        self.profile = ui.SegmentedControl()
        self.cfg = None           # ytdl_sites.toml, loaded with yt-dlp
        self.profile.segments = ['Video']
        self.profile.selected_index = 0
        self.profile.tint_color = theme.AMBER
        self.profile.action = self.on_profile
        self.profile_note = theme.label('', 11, theme.MUTED, align=ui.ALIGN_LEFT)
        self.mode = ui.SegmentedControl()
        self.mode.segments = ['With video', 'Audio only']
        self.mode.selected_index = storage.load(APP, 'prefs.json', {}).get('mode', 0)
        self.mode.tint_color = theme.CYAN
        self.mode.action = self.on_mode
        self.meta_defaults = {}   # profile -> default field values for this page
        self.name_default = ''
        self.lang_hdr = self._hdr('AUDIO LANGUAGE')
        self.lang_btn = theme.button('', self.on_language, size=14, bold=False)
        self.lang_btn.alignment = ui.ALIGN_LEFT
        self.langs, self.lang = [], None
        self.fmt_hdr = self._hdr('FORMAT')
        self.fmt_btn = theme.button('', self.on_format, size=14, bold=False)
        self.fmt_btn.alignment = ui.ALIGN_LEFT
        self.fmt_note = theme.label('', 12, theme.AMBER, align=ui.ALIGN_LEFT, lines=2)
        self.name_hdr = self._hdr('FILE NAME')
        self.name_field = ui.TextField()
        self._style_field(self.name_field)
        self.meta_hdr = self._hdr('METADATA')
        self.meta_switch = ui.Switch()
        self.meta_switch.value = True
        self.meta_switch.action = lambda s: self.relayout()
        self.meta_switch_lbl = theme.label('Write tags into the file', 14, theme.TEXT, align=ui.ALIGN_LEFT)
        self.meta_fields = {}
        self.meta_labels = {}
        for key in mediatags.FIELDS:
            tf = ui.TextField()
            self._style_field(tf, size=14)
            if key in ('date', 'track', 'disc'):
                tf.keyboard_type = ui.KEYBOARD_NUMBER_PAD
            self.meta_fields[key] = tf
            self.meta_labels[key] = theme.label(key.title(), 12, theme.MUTED, align=ui.ALIGN_LEFT)
        self.cover_switch = ui.Switch()
        self.cover_switch.value = True
        self.cover_lbl = theme.label('Embed thumbnail as cover art', 14, theme.TEXT, align=ui.ALIGN_LEFT)
        # audiobook extras
        self.ch_switch = ui.Switch()
        self.ch_switch.value = True
        self.ch_lbl = theme.label('', 14, theme.TEXT, align=ui.ALIGN_LEFT)
        self.ch_btn = theme.button('View', self.on_chapters, size=13)
        self.m4b_switch = ui.Switch()
        self.m4b_switch.value = True
        self.m4b_lbl = theme.label('Save as audiobook (.m4b)', 14, theme.TEXT, align=ui.ALIGN_LEFT)
        self.dl_btn = theme.button('Download', self.on_download, size=17, bg=theme.AMBER, fg=theme.BG)
        self.progress_bg = ui.View(background_color=theme.PANEL)
        self.progress_bg.corner_radius = 4
        self.progress_fg = ui.View(background_color=theme.CYAN)
        self.progress_fg.corner_radius = 4
        self.progress_bg.add_subview(self.progress_fg)
        self.save_btn = theme.button('Save again…', self.on_save_again, size=15)
        self.share_btn = theme.button('Share', self.on_share, size=15)
        for v in ([self.thumb, self.title_lbl, self.sub_lbl, self.profile, self.profile_note, self.mode,
                   self.lang_hdr, self.lang_btn, self.fmt_hdr, self.fmt_btn, self.fmt_note,
                   self.name_hdr, self.name_field, self.meta_hdr, self.meta_switch, self.meta_switch_lbl]
                  + [x for k in self.meta_fields for x in (self.meta_labels[k], self.meta_fields[k])]
                  + [self.cover_switch, self.cover_lbl, self.ch_switch, self.ch_lbl, self.ch_btn,
                     self.m4b_switch, self.m4b_lbl, self.dl_btn, self.progress_bg, self.save_btn, self.share_btn]):
            sv.add_subview(v)

        self.right_button_items = [ui.ButtonItem(title='yt-dlp', action=self.on_tools)]
        self.refresh()
        threading.Thread(target=self._install_worker, args=(False,), name='ytdl-install', daemon=True).start()

    # ---- small view helpers ----
    def _style_field(self, tf, size=16):
        tf.background_color = theme.PANEL
        tf.text_color = theme.TEXT
        tf.tint_color = theme.AMBER
        tf.font = (theme.FONT, size)
        tf.bordered = False
        tf.corner_radius = 8

    def _hdr(self, text):
        return theme.label(text, 11, theme.MUTED, bold=True, align=ui.ALIGN_LEFT)

    @property
    def profile_key(self):
        names = list(self.cfg['profiles']) if self.cfg else ['video']
        return names[min(self.profile.selected_index, len(names) - 1)]

    @property
    def prof(self):
        return self.cfg['profiles'][self.profile_key] if self.cfg else {'fields': [], 'audio_only': False}

    @property
    def mode_key(self):
        if self.prof.get('audio_only'):
            return 'audio'
        return ('video', 'audio')[self.mode.selected_index]

    @property
    def chapters(self):
        return (self.info or {}).get('chapters') or []

    @property
    def can_m4b(self):
        cur = self.current
        return bool(cur and cur['kind'] == 'audio' and cur['ext'] in ('m4a', 'mp4') and not cur['hls'])

    @property
    def options(self):
        return lang_filter(self.video if self.mode_key == 'video' else self.audio, self.lang)

    @property
    def current(self):
        return self.choice.get(self.mode_key)

    # ---- layout ----
    def layout(self):
        W, p = self.width, 8
        self.url.frame = (p, p, W - 3 * p - 70, 40)
        self.paste_btn.frame = (W - p - 70, p, 70, 40)
        self.status.frame = (p + 4, 52, W - 2 * p - 8, 40)
        self.scroll.frame = (0, 96, W, self.height - 96)
        self.relayout()

    def _row(self, lbl, sw, y, text, enabled=True, gap=0):
        """A label with a switch on the right; returns the next y."""
        W, p = self.width, 8
        lbl.text, lbl.text_color, sw.enabled = text, theme.TEXT if enabled else theme.MUTED, enabled
        lbl.frame = (p + 2, y, W - 2 * p - 60 - gap, 31)
        sw.frame = (W - p - 51, y, 51, 31)
        return y + 31 + 8

    def relayout(self):
        W, p = self.width, 8
        y, inner, half = p, W - 2 * p, (W - 3 * p) / 2.0
        self.scroll.hidden = self.info is None
        if self.info is None:
            return
        tw = 72 * 16 / 9.0
        self.thumb.frame = (p, y, tw, 72)
        self.title_lbl.frame = (2 * p + tw, y, W - 3 * p - tw, 40)
        self.sub_lbl.frame = (2 * p + tw, y + 40, W - 3 * p - tw, 32)
        y += 84
        self.profile.frame = (p, y, inner, 32)
        self.profile_note.frame = (p + 2, y + 34, inner, 16)
        y += 56
        self.mode.hidden = bool(self.prof.get('audio_only'))
        if not self.mode.hidden:
            self.mode.frame = (p, y, inner, 30)
            y += 40
        self.lang_hdr.hidden = self.lang_btn.hidden = len(self.langs) < 2
        if not self.lang_btn.hidden:
            self.lang_hdr.frame = (p + 2, y, inner, 14)
            self.lang_btn.frame = (p, y + 16, inner, 40)
            y += 60
        self.fmt_hdr.frame = (p + 2, y, inner, 14)
        self.fmt_btn.frame = (p, y + 16, inner, 40)
        y += 60
        self.fmt_note.hidden = not self.fmt_note.text
        if self.fmt_note.text:
            self.fmt_note.frame = (p + 2, y, inner - 4, 32)
            y += 34
        self.name_hdr.frame = (p + 2, y + 6, inner, 14)
        self.name_field.frame = (p, y + 22, inner, 36)
        y += 70
        cur = self.current
        tagg = bool(cur and cur['taggable'])
        self.meta_hdr.frame = (p + 2, y, inner, 14)
        y = self._row(self.meta_switch_lbl, self.meta_switch, y + 18, 'Write tags into the file' if tagg else
                      ('Tags: not possible for .%s' % cur['ext'] if cur else 'Tags'), tagg)
        show = tagg and self.meta_switch.value
        fields = self.prof['fields'] if show else []
        keys = set(f['key'] for f in fields)
        for k in self.meta_fields:
            self.meta_fields[k].hidden = self.meta_labels[k].hidden = k not in keys
        self.cover_switch.hidden = self.cover_lbl.hidden = not show
        i = 0
        while i < len(fields):  # consecutive `half` fields share a row
            row = fields[i:i + 2] if fields[i].get('half') and fields[i + 1:i + 2] and fields[i + 1].get('half') else fields[i:i + 1]
            for j, f in enumerate(row):
                x, w = p + j * (half + p), inner if len(row) == 1 else half
                self.meta_labels[f['key']].text = f.get('label', f['key'].title())
                self.meta_labels[f['key']].frame = (x + 2, y, w, 14)
                self.meta_fields[f['key']].frame = (x, y + 15, w, 34)
            y, i = y + 55, i + len(row)
        if show:
            y = self._row(self.cover_lbl, self.cover_switch, y, 'Embed album art (cropped square)'
                          if self.prof.get('square_cover') else 'Embed thumbnail as cover art')
        book = bool(self.prof.get('m4b'))
        for v in (self.ch_switch, self.ch_lbl, self.ch_btn, self.m4b_switch, self.m4b_lbl):
            v.hidden = not book
        if book:
            n, can = len(self.chapters), self.can_m4b
            self.ch_btn.hidden = not n
            self.ch_btn.frame = (W - p - 51 - 8 - 56, y + 2, 56, 27)
            y = self._row(self.ch_lbl, self.ch_switch, y, ('Chapters: %d from the page' % n) if n else
                          'No chapters on this page', bool(n) and can, gap=64)
            y = self._row(self.m4b_lbl, self.m4b_switch, y, 'Save as audiobook (.m4b)' if can else
                          '.m4b needs an m4a audio format', can)
        self.dl_btn.frame = (p, y + 6, inner, 48)
        self.progress_bg.frame = (p, y + 62, inner, 8)
        y += 82
        done = self.last_file is not None and os.path.exists(self.last_file)
        self.save_btn.hidden = self.share_btn.hidden = not done
        if done:
            self.save_btn.frame = (p, y, half, 40)
            self.share_btn.frame = (2 * p + half, y, half, 40)
            y += 48
        self.scroll.content_size = (W, y + 260)  # room to scroll fields above the keyboard

    def refresh(self):
        cur = self.current
        if self.info is not None:
            self.fmt_btn.title = '  %s   ▾' % (cur['label'] if cur else 'No %s formats%s' % (
                self.mode_key, ' in this language' if self.lang else ' on this page'))
            self.lang_btn.title = '  %s   ▾' % next((n for c, n, _ in self.langs if c == self.lang), '')
            note = ''
            if cur is None and self.mode_key == 'audio' and self.video:
                note = 'This site serves no separate audio. Choose Video.'
            elif cur is None and self.mode_key == 'video' and self.lang:
                note = ('No video comes with this audio language: the site only offers it as a separate audio '
                        'track, and joining the two needs ffmpeg. Choose Audio only, or another language.')
            elif cur and cur['kind'] == 'video':
                note = 'This stream has no sound, and there is no ffmpeg to add it. Pick a format without "no audio".'
            elif cur and cur['hls']:
                note = 'HLS stream: saved as MPEG-TS data; some players and tagging won\'t handle it.'
            elif cur and self.prof.get('audio_only') and not cur['taggable']:
                note = '.%s can\'t carry tags, cover%s. Pick an m4a format.' % (
                    cur['ext'], ' or chapters' if self.prof.get('m4b') else '')
            elif cur and cur['kind'] == 'audio' and self.prof.get('audio_only'):
                better = [o for o in lang_filter(self.audio, self.lang) if o['abr'] > cur['abr'] + 8 and not o['taggable']]
                if better:
                    note = '%s is a little higher bitrate but can\'t hold tags%s; m4a chosen.' % (
                        better[0]['label'].split(' · ')[0] + ' ' + better[0]['label'].split(' · ')[1],
                        '/chapters' if self.prof.get('m4b') else '')
            self.fmt_note.text = note
        busy = self.busy
        self.dl_btn.title = 'Cancel' if busy == 'download' else 'Download'
        self.dl_btn.background_color = theme.RED if busy == 'download' else theme.AMBER
        self.dl_btn.enabled = busy in (None, 'download') and cur is not None
        self.dl_btn.alpha = 1.0 if self.dl_btn.enabled else 0.5
        self.paste_btn.enabled = busy not in ('install', 'download')
        self.relayout()

    # ---- status / progress (thread-safe) ----
    @on_main_thread
    def set_status(self, text, color=None):
        self.status.text = text
        self.status.text_color = color or theme.MUTED

    @on_main_thread
    def set_progress(self, frac):
        frac = max(0.0, min(1.0, frac or 0.0))
        w = self.progress_bg.width
        self.progress_fg.frame = (0, 0, w * frac, self.progress_bg.height)

    @on_main_thread
    def set_busy(self, what):
        self.busy = what
        self.refresh()

    # ---- install ----
    def _install_worker(self, update):
        self.set_busy('install')
        try:
            if update:
                v, changed = pydeps.install('yt-dlp', self.set_status)
                pydeps.drop_modules('yt_dlp')
                mv, _ = pydeps.install('mutagen', self.set_status)
                pydeps.drop_modules('mutagen')
                msg = ('Updated to yt-dlp %s' if changed else 'yt-dlp %s is the newest for this Python') % v
            else:
                v = pydeps.ensure('yt-dlp', self.set_status)
                pydeps.ensure('mutagen', self.set_status)
                msg = None
            if on_ios():
                no_subprocesses()
            import yt_dlp  # verifies the wheel imports on this Python
            _log.info("yt-dlp %s imported", yt_dlp.version.__version__)
            self._use_settings(load_settings())
            self.ytdlp_version = v
            self.set_status(msg or 'yt-dlp %s ready. Paste a link.' % v)
        except Exception as e:
            _log.exception('yt-dlp install failed')
            self.set_status('Could not set up yt-dlp: %s' % _clean_error(e), theme.RED)
        finally:
            self.set_busy(None)
            if self.ytdlp_version and not update and URL_RE.search(self.url.text or ''):
                self._fetch_main(False)

    @on_main_thread
    def _use_settings(self, cfg):
        self.cfg = cfg
        self.profile.segments = [p.get('label', n.title()) for n, p in cfg['profiles'].items()]
        self.profile.selected_index = 0
        self.refresh()

    # ---- link handling ----
    def on_paste(self, sender):
        text = clipboard.get() or ''
        m = URL_RE.search(text)
        if not m:
            console.hud_alert('No link on the clipboard', 'error', 1)
            return
        self.url.text = m.group(0)
        self.fetch(force=True)

    def url_changed(self):
        """Typing/pasting in the field: fetch once it settles on a new link."""
        if self.timer is not None:
            self.timer.cancel()
        text = (self.url.text or '').strip()
        if not URL_RE.fullmatch(text) or text == self.fetched_url:
            return
        self.timer = threading.Timer(0.7, lambda: self._fetch_main(False))
        self.timer.daemon = True
        self.timer.start()

    @on_main_thread
    def _fetch_main(self, force):
        self.fetch(force)

    def fetch(self, force=False):
        m = URL_RE.search(self.url.text or '')
        if not m:
            return
        url = m.group(0)
        if self.busy in ('download', 'fetch', 'install') or (url == self.fetched_url and not force):
            return
        if not self.ytdlp_version:
            self.set_status('Still setting up yt-dlp; the link will load when it is ready.')
            return
        self.fetched_url = url
        threading.Thread(target=self._fetch_worker, args=(url,), name='ytdl-fetch', daemon=True).start()

    def _fetch_worker(self, url):
        if on_ios():
            no_subprocesses()
        import yt_dlp
        self.set_busy('fetch')
        self.set_status('Reading %s…' % url[:60])
        t0 = time.time()
        try:
            page = resolve_link(self.cfg, url)
            if page != url:
                self.set_status('Following share link → %s' % page[:60])
            url = self.page_url = page
            opts = dict(base_opts(), **site_opts(self.cfg, url))
            opts['skip_download'] = True
            with yt_dlp.YoutubeDL(opts) as y:
                info = y.extract_info(url, download=False)
                if info.get('_type') == 'playlist':
                    entries = [e for e in (info.get('entries') or []) if e]
                    if not entries:
                        raise RuntimeError('playlist has no playable entries')
                    info = entries[0]
                    if info.get('_type') == 'url':
                        info = y.extract_info(info['url'], download=False)
                info = y.sanitize_info(info)
        except Exception as e:
            msg = _clean_error(e)
            _log.warning('fetch failed for %s: %s', url, msg)
            self.fetched_url = None
            if re.search(r'/login\b|login required|log in', msg, re.I):
                msg = ('%s wants a login for this link: the post isn\'t public, or the site refused an '
                       'anonymous visit.' % (_host(url).replace('www.', '') or 'The site'))
            self.set_status('Couldn\'t read that link: %s' % msg[:240], theme.RED)
            self.set_busy(None)
            return
        video, audio = split_formats(info)
        _log.info('fetched %s in %.1fs: %s, %d video / %d audio formats', info.get('extractor_key'),
                  time.time() - t0, info.get('title'), len(video), len(audio))
        thumb = None
        turl = best_thumb(info)
        if turl:
            try:
                req = urllib.request.Request(turl, headers={'User-Agent': 'Mozilla/5.0'})
                with urllib.request.urlopen(req, timeout=15) as r:
                    thumb = r.read(4 * 1024 * 1024)
            except Exception as e:
                _log.info('thumbnail fetch failed: %s', e)
        self._show(info, video, audio, thumb)

    @on_main_thread
    def _show(self, info, video, audio, thumb):
        self.info, self.video, self.audio, self.thumb_bytes = info, video, audio, thumb
        self.langs = languages(video, audio)
        wanted = (storage.load(APP, 'prefs.json', {}) or {}).get('lang') or self.cfg.get('audio_language')
        self.lang = pick_language(self.langs, wanted) if len(self.langs) > 1 else None
        self._choose_defaults()
        names = list(self.cfg['profiles'])
        prof, why = detect_profile(self.cfg, info, self.page_url or self.fetched_url or '')
        if prof not in names or (self.cfg['profiles'][prof].get('audio_only') and not audio):
            prof, why = self.cfg.get('default_profile', names[0]), None  # nothing audio-only to work with
        self.profile.selected_index = names.index(prof) if prof in names else 0
        self.profile_note.text = ('Auto: %s' % why) if why else ''
        self.meta_defaults = dict((n, default_meta(info, p)) for n, p in self.cfg['profiles'].items())
        if self.choice[self.mode_key] is None:  # this page only has the other kind
            other = 'audio' if self.mode_key == 'video' else 'video'
            if self.choice[other] is not None:
                self.mode.selected_index = ('video', 'audio').index(other)
        self.last_file = None
        self._shown_profile = self.profile_key
        self.title_lbl.text = info.get('title') or info.get('id') or ''
        bits = [info.get('uploader') or info.get('channel'), human_time(info.get('duration')),
                info.get('extractor_key')]
        self.sub_lbl.text = ' · '.join(b for b in bits if b)
        try:
            self.thumb.image = ui.Image.from_data(thumb) if thumb else None
        except Exception:
            self.thumb.image = None
        meta = self.meta_defaults[self.profile_key]
        for k, tf in self.meta_fields.items():
            tf.text = meta.get(k, '')
        self.name_default = default_name(meta, self.prof) if meta.get('title') else safe_name(info.get('id'))
        self.name_field.text = self.name_default
        self.set_progress(0)
        self.busy = None
        if video or audio:
            ch = len(info.get('chapters') or [])
            self.status.text = '%d video and %d audio formats%s.' % (len(video), len(audio),
                                                                  ', %d chapters' % ch if ch else '')
            self.status.text_color = theme.MUTED
        else:
            yt = 'youtube' in (info.get('extractor_key') or '').lower()
            self.status.text = ('YouTube offered no downloadable streams: it needs a JavaScript runtime to unlock '
                                'them, and iOS can\'t run one.' if yt else
                                'No downloadable formats on this page (it may need a login or a JavaScript runtime).')
            self.status.text_color = theme.RED
        self.refresh()

    # ---- options ----
    def on_profile(self, sender):
        """Swap in the new profile's defaults, but only where the user hasn't typed."""
        new = self.profile_key
        old = getattr(self, '_shown_profile', None) or new
        if self.info is not None and self.meta_defaults:
            od, nd = self.meta_defaults.get(old, {}), self.meta_defaults.get(new, {})
            for k, tf in self.meta_fields.items():
                if (tf.text or '') == (od.get(k) or ''):
                    tf.text = nd.get(k, '')
            if (self.name_field.text or '') == self.name_default:
                self.name_default = default_name(nd, self.prof) if nd.get('title') else self.name_default
                self.name_field.text = self.name_default
        self._shown_profile = new
        self.profile_note.text = ''
        self.refresh()

    @on_main_thread
    def on_chapters(self, sender):
        lines = chapter_lines(self.chapters)
        if lines:
            dialogs.list_dialog('%d chapters' % len(lines), lines)

    def _choose_defaults(self):
        self.choice = dict((m, default_choice(lang_filter(lst, self.lang), m))
                           for m, lst in (('video', self.video), ('audio', self.audio)))
        v = self.choice['video']
        if v and v['kind'] == 'video' and any(o['kind'] == 'muxed' for o in self.video):
            self.choice['video'] = None  # never default to a silent stream just because of the language

    @log.bg
    def on_language(self, sender):
        labels = [('✓ ' if c == self.lang else '') + name for c, name, _ in self.langs]
        pick = dialogs.list_dialog('Audio language', labels)
        if pick is not None:
            self._set_language(self.langs[labels.index(pick)])

    @on_main_thread
    def _set_language(self, lang):
        code, _, pref = lang
        self.lang = code
        prefs = storage.load(APP, 'prefs.json', {}) or {}
        prefs['lang'] = 'original' if pref >= 10 else code  # remembered for the next link
        storage.save(APP, 'prefs.json', prefs)
        self._choose_defaults()
        self.refresh()

    def on_mode(self, sender):
        prefs = storage.load(APP, 'prefs.json', {}) or {}
        prefs['mode'] = self.mode.selected_index
        storage.save(APP, 'prefs.json', prefs)
        self.refresh()

    @log.bg
    def on_format(self, sender):
        opts = self.options
        if not opts:
            console.hud_alert('No %s formats on this page' % self.mode_key, 'error', 1)
            return
        labels = [('✓ ' if o is self.current else '') + o['label'] + ('' if o['taggable'] else '  (no tags)')
                  for o in opts]
        pick = dialogs.list_dialog('%s format' % self.mode_key.title(), labels)
        if pick is None:
            return
        self._choose(opts[labels.index(pick)])

    @on_main_thread
    def _choose(self, o):
        self.choice[self.mode_key] = o
        self.refresh()

    # ---- download ----
    def on_download(self, sender):
        if self.busy == 'download':
            self.cancel = True
            self.set_status('Cancelling…')
            return
        cur = self.current
        if cur is None or self.fetched_url is None:
            return
        for tf in [self.name_field, self.url] + list(self.meta_fields.values()):
            tf.end_editing()
        prof = self.profile_key
        tagging = cur['taggable'] and self.meta_switch.value
        p = self.prof
        shown = [f['key'] for f in p['fields']]
        book = bool(p.get('m4b')) and self.can_m4b
        job = {
            'url': self.page_url or self.fetched_url, 'fmt': cur, 'name': safe_name(self.name_field.text or self.info.get('title')),
            'profile': prof,
            'tags': dict((k, self.meta_fields[k].text) for k in shown) if tagging else None,
            'cover': self.thumb_bytes if (tagging and self.cover_switch.value) else None,
            'square': bool(p.get('square_cover')),
            'kind': p.get('media_kind') or None,
            'chapters': self.chapters if (book and self.ch_switch.value) else None,
            'm4b': book and self.m4b_switch.value,
        }
        self.cancel = False
        threading.Thread(target=self._download_worker, args=(job,), name='ytdl-download', daemon=True).start()

    def _progress(self, d):
        """yt-dlp progress hook. Raising Cancelled is how a download is stopped, so it must
        not go through log.instrument (which would log every cancel as a crash)."""
        if self.cancel:
            raise Cancelled()
        if d.get('status') != 'downloading':
            return
        now = time.time()
        if now - self._last_progress < 0.25:
            return
        self._last_progress = now
        done = d.get('downloaded_bytes') or 0
        total = d.get('total_bytes') or d.get('total_bytes_estimate')
        frac = done / float(total) if total else None
        speed = d.get('speed')
        eta = d.get('eta')
        txt = 'Downloading %s%s%s%s' % (human_size(done), ' of %s' % human_size(total) if total else '',
                                        '  ·  %s/s' % human_size(speed) if speed else '',
                                        '  ·  %s left' % human_time(eta) if eta else '')
        self.set_status(txt)
        if frac is not None:
            self.set_progress(frac)

    _progress._pt_guarded = True  # log.instrument skips it

    def _download_worker(self, job):
        if on_ios():
            no_subprocesses()
        import yt_dlp
        self.set_busy('download')
        self.set_progress(0)
        tmp = _dir('tmp')
        for name in os.listdir(tmp):  # leftovers from earlier runs
            try:
                os.remove(os.path.join(tmp, name))
            except OSError:
                pass
        fmt = job['fmt']
        opts = dict(base_opts(), concurrent_fragment_downloads=4)
        opts.update(site_opts(self.cfg, job['url']))  # per-site yt-dlp options from ytdl_sites.toml
        opts.update(format=fmt['id'], progress_hooks=[self._progress],
                    outtmpl={'default': os.path.join(tmp, '%(id)s.%(ext)s')})
        _log.info('download %s format %s (%s)', job['url'], fmt['id'], fmt['label'])
        try:
            with yt_dlp.YoutubeDL(opts) as y:
                info = y.extract_info(job['url'], download=True)
                if info.get('_type') == 'playlist':
                    info = next(e for e in info.get('entries') or [] if e)
            reqs = info.get('requested_downloads') or []
            src = reqs[0].get('filepath') if reqs else None
            if not src or not os.path.exists(src):
                cands = [os.path.join(tmp, n) for n in os.listdir(tmp) if not n.endswith(('.part', '.ytdl'))]
                src = max(cands, key=os.path.getsize) if cands else None
            if not src:
                raise RuntimeError('download finished but no file was produced')
        except Exception as e:
            cancelled = self.cancel or isinstance(e, Cancelled) or 'Cancelled' in type(e).__name__
            if cancelled:
                self.set_status('Cancelled.')
            else:
                _log.warning('download failed: %s', _clean_error(e))
                self.set_status('Download failed: %s' % _clean_error(e)[:240], theme.RED)
            self.set_progress(0)
            self.set_busy(None)
            return
        self.set_progress(1)
        dest, notes = self._postprocess(src, job)
        note = (' ' + ' '.join(notes)) if notes else ''
        size = human_size(os.path.getsize(dest))
        _log.info('downloaded %s (%s)%s', os.path.basename(dest), size, note)
        self.set_status('Done: %s (%s).%s Choose where to save it.' % (os.path.basename(dest), size, note), theme.GREEN)
        self._finish(dest)

    def _postprocess(self, src, job):
        """Container fix / chapters / .m4b, then tags. Returns (final path, notes)."""
        notes = []
        out_dir = _dir('out')
        for name in os.listdir(out_dir):  # keep only the newest file around
            try:
                os.remove(os.path.join(out_dir, name))
            except OSError:
                pass
        ext = os.path.splitext(src)[1].lower()
        dest = os.path.join(out_dir, job['name'] + ext)
        if job['fmt']['kind'] == 'audio' and ext in ('.m4a', '.mp4'):
            target = os.path.join(out_dir, job['name'] + ('.m4b' if job['m4b'] else '.m4a'))
            self.set_status('Preparing %s…' % ('audiobook' if job['m4b'] else 'file'))
            try:
                r = mp4edit.remux(src, target, chapters=job['chapters'], audiobook=job['m4b'])
                os.remove(src)
                dest = target
                if job['m4b']:
                    notes.append('Audiobook with %d chapters.' % r['chapters'] if r['chapters'] else 'Audiobook.')
                elif r['chapters']:
                    notes.append('%d chapters.' % r['chapters'])
                _log.info('remuxed %s: %d samples, %.0fs, %d chapters, was fragmented: %s',
                          os.path.basename(target), r['samples'], r['seconds'], r['chapters'], r['was_fragmented'])
            except Exception as e:
                _log.exception('remux failed; keeping the original container')
                notes.append('(Kept original container: %s)' % e)
        if not os.path.exists(dest):
            shutil.move(src, dest)
        if job['tags'] is not None:
            try:
                cover = mediatags.to_cover(job['cover'], square=job['square']) if job['cover'] else None
                mediatags.write(dest, job['tags'], cover, kind=job['kind'])
                notes.append('Tags%s written.' % (' and cover' if cover else ''))
            except Exception as e:
                _log.exception('tagging failed')
                notes.append('(Tags not written: %s)' % e)
        return dest, notes

    @on_main_thread
    def _finish(self, path):
        self.last_file = path
        self.busy = None
        self.refresh()
        self._save(path)

    def _save(self, path):
        from ptlib import savefile

        def done(saved):
            self.set_status(('Saved %s.' if saved else 'Not saved. Use "Save again…" or Share for %s.')
                            % os.path.basename(path), theme.GREEN if saved else theme.MUTED)
        savefile.save(path, done)

    def on_save_again(self, sender):
        if self.last_file and os.path.exists(self.last_file):
            self._save(self.last_file)

    def on_share(self, sender):
        if self.last_file and os.path.exists(self.last_file):
            console.open_in(self.last_file)

    # ---- tools ----
    @log.bg
    def on_tools(self, sender):
        st = pydeps.state()
        y = st.get('yt-dlp', {}).get('version', 'not installed')
        m = st.get('mutagen', {}).get('version', 'not installed')
        opts = ['Update yt-dlp and mutagen', 'Copy page info (debug)']
        pick = dialogs.list_dialog('yt-dlp %s · mutagen %s · Python %d.%d' % ((y, m) + sys.version_info[:2]), opts)
        if pick == opts[0]:
            if self.busy:
                console.hud_alert('Busy: try again in a moment', 'error', 1)
                return
            threading.Thread(target=self._install_worker, args=(True,), name='ytdl-update', daemon=True).start()
        elif pick == opts[1]:
            if not self.info:
                console.hud_alert('Read a link first', 'error', 1)
                return
            lines = ['%s  %s' % (self.info.get('extractor_key'), self.info.get('webpage_url'))]
            for o in self.video + self.audio:
                lines.append('%-8s %-6s %s' % (o['id'], o['kind'], o['label']))
            clipboard.set('\n'.join(lines))
            console.hud_alert('Copied')

    def stop(self):
        self.cancel = True
        if self.timer is not None:
            self.timer.cancel()


def make_view():
    return DownloaderView()
