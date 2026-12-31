"""Fitness model: activities, calories, stats, calisthenics skill trees, Apple Health bridge.

Pure Python (no ui) so it can be tested anywhere. Units are stored metric (km, kg, seconds);
the app converts for display.

Apple Health: Pythonista has no HealthKit entitlement, so the app talks to Health through two
Shortcuts the user builds once (see HEALTH_SETUP). Writing: the app opens
shortcuts://x-callback-url/run-shortcut with a JSON payload; the shortcut logs each workout and
copies "PTHEALTHOK" to the clipboard. Reading: the shortcut finds recent workouts / steps /
weight and copies lines starting with "PTHEALTH1" to the clipboard; the app picks them up when
you come back.
"""
import json
import re
import time
from datetime import datetime, timezone
from urllib.parse import quote

DISCIPLINES = [('cardio', 'Cardio'), ('cali', 'Calisthenics'), ('strength', 'Strength'),
               ('mobility', 'Mobility'), ('sports', 'Sports')]
DISC_NAME = dict(DISCIPLINES)

# key, label, discipline, MET, Apple Health workout name, tracks distance
ACTIVITIES = [
    ('run', 'Run', 'cardio', 9.8, 'Running', True),
    ('walk', 'Walk', 'cardio', 3.5, 'Walking', True),
    ('cycle', 'Cycle', 'cardio', 7.5, 'Cycling', True),
    ('swim', 'Swim', 'cardio', 7.0, 'Swimming', True),
    ('row', 'Row', 'cardio', 7.0, 'Rowing', True),
    ('hike', 'Hike', 'cardio', 6.0, 'Hiking', True),
    ('elliptical', 'Elliptical', 'cardio', 5.0, 'Elliptical', False),
    ('stairs', 'Stair climber', 'cardio', 8.8, 'Stair Climbing', False),
    ('rope', 'Jump rope', 'cardio', 11.0, 'Jump Rope', False),
    ('hiit', 'HIIT', 'cardio', 8.0, 'High Intensity Interval Training', False),
    ('cardio', 'Other cardio', 'cardio', 6.0, 'Mixed Cardio', False),
    ('cali', 'Calisthenics', 'cali', 5.5, 'Functional Strength Training', False),
    ('strength', 'Weights', 'strength', 5.0, 'Traditional Strength Training', False),
    ('yoga', 'Yoga', 'mobility', 2.5, 'Yoga', False),
    ('stretch', 'Stretching', 'mobility', 2.3, 'Flexibility', False),
    ('pilates', 'Pilates', 'mobility', 3.0, 'Pilates', False),
    ('roll', 'Foam rolling', 'mobility', 2.0, 'Flexibility', False),
    ('mobdrill', 'Mobility drills', 'mobility', 2.5, 'Flexibility', False),
    ('soccer', 'Soccer', 'sports', 7.0, 'Soccer', False),
    ('basketball', 'Basketball', 'sports', 6.5, 'Basketball', False),
    ('volleyball', 'Volleyball', 'sports', 4.0, 'Volleyball', False),
    ('tennis', 'Tennis', 'sports', 7.3, 'Tennis', False),
    ('pickleball', 'Pickleball', 'sports', 4.5, 'Pickleball', False),
    ('climb', 'Climbing', 'sports', 8.0, 'Climbing', False),
    ('martial', 'Martial arts', 'sports', 10.0, 'Martial Arts', False),
    ('boxing', 'Boxing', 'sports', 9.0, 'Boxing', False),
    ('golf', 'Golf', 'sports', 4.5, 'Golf', False),
    ('sport', 'Other sport', 'sports', 6.0, 'Other', False),
]
ACT = dict((a[0], a) for a in ACTIVITIES)
BY_HEALTH = {}
for _a in ACTIVITIES:
    BY_HEALTH.setdefault(_a[4].lower(), _a[0])
BY_HEALTH.update({'traditional strength training': 'strength', 'functional strength training': 'cali',
                  'core training': 'cali', 'flexibility': 'stretch', 'cooldown': 'stretch',
                  'outdoor run': 'run', 'indoor run': 'run', 'outdoor walk': 'walk', 'indoor walk': 'walk',
                  'outdoor cycle': 'cycle', 'indoor cycle': 'cycle', 'pool swim': 'swim',
                  'open water swim': 'swim', 'other': 'sport'})

STRENGTH_LIFTS = ['Back squat', 'Bench press', 'Deadlift', 'Overhead press', 'Barbell row', 'Front squat',
                  'Romanian deadlift', 'Hip thrust', 'Incline bench press', 'Lat pulldown', 'Leg press',
                  'Dumbbell curl', 'Triceps extension', 'Lunge', 'Kettlebell swing']

KM_PER_MI = 1.609344
KG_PER_LB = 0.45359237


# ---------------------------------------------------------------- basics
def calories(act, minutes, kg, km=None):
    """Active kcal ≈ (MET − 1) × kg × hours (net of resting). Running/walking/cycling use speed."""
    met = ACT[act][3] if act in ACT else 6.0
    if km and minutes:
        kmh = km / (minutes / 60.0)
        if act == 'run':
            met = max(6.0, 1.02 * kmh)            # ~1 MET per km/h
        elif act == 'walk':
            met = max(2.5, min(6.0, 0.9 * kmh - 0.6))
        elif act == 'cycle':
            met = max(4.0, min(16.0, 0.47 * kmh - 0.2))
    return max(0.0, (met - 1.0) * kg * minutes / 60.0)


def pace_str(sec_per_unit):
    if not sec_per_unit or sec_per_unit <= 0 or sec_per_unit > 6000:
        return '–'
    m, s = divmod(int(round(sec_per_unit)), 60)
    return '%d:%02d' % (m, s)


def dur_str(sec):
    sec = int(round(sec or 0))
    h, rem = divmod(sec, 3600)
    m = rem // 60
    return '%d h %02d min' % (h, m) if h else '%d min' % m


def e1rm(kg, reps):
    """Estimated one-rep max (Epley); a single is itself."""
    if not kg or not reps:
        return 0.0
    return kg if reps == 1 else kg * (1 + reps / 30.0)


def day_key(t):
    return time.strftime('%Y-%m-%d', time.localtime(t))


def day_start(t):
    lt = time.localtime(t)
    return time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, 0, 0, 0, 0, 0, -1))


def week_start(t):
    d = day_start(t)
    return day_start(d - time.localtime(d).tm_wday * 86400 + 3600)


# ---------------------------------------------------------------- entries
_ids = [0]


def new_id():
    _ids[0] += 1
    return '%x%03x' % (int(time.time() * 1000), _ids[0] % 4096)


def entry(act, t, minutes, km=None, kcal=None, hr=None, rpe=None, notes='', kg=70.0, src='app', sets=None):
    a = ACT.get(act, ACT['sport'])
    e = {'id': new_id(), 'act': a[0], 'disc': a[2], 't': float(t), 'dur': float(minutes) * 60.0,
         'km': float(km) if km else None, 'hr': hr, 'rpe': rpe, 'notes': notes or '', 'src': src,
         'synced': src == 'health', 'sets': sets or []}
    e['kcal'] = float(kcal) if kcal else round(calories(a[0], minutes, kg, km))
    return e


def session_for(entries, disc, t=None, kg=70.0):
    """Today's open calisthenics / strength session (created when missing)."""
    t = time.time() if t is None else t
    dk = day_key(t)
    for e in reversed(entries):
        if e['disc'] == disc and e.get('src') == 'app' and day_key(e['t']) == dk and 'sets' in e:
            return e
    e = entry('cali' if disc == 'cali' else 'strength', t, 0, kg=kg)
    entries.append(e)
    return e


SET_MIN = {'cali': 3.0, 'strength': 3.0}


def add_set(sess, s, kg=70.0):
    """s: {'ex', 'reps'} | {'ex', 'hold'} | {'ex', 'reps', 'kg', 'sets'}. Duration and kcal grow
    by ~3 min of work+rest per set (an estimate; edit the entry to correct it)."""
    s = dict(s)
    s['t'] = time.time()
    n = int(s.get('sets') or 1)
    sess['sets'].append(s)
    sess['dur'] = sess.get('dur', 0) + n * SET_MIN.get(sess['disc'], 3.0) * 60
    sess['kcal'] = round(calories(sess['act'], sess['dur'] / 60.0, kg))
    sess['synced'] = False
    return sess


def summary(e, dist='mi', mass='lb'):
    a = ACT.get(e['act'], ACT['sport'])
    bits = [a[1]]
    if e.get('km'):
        d = e['km'] / (KM_PER_MI if dist == 'mi' else 1.0)
        bits.append('%.2f %s' % (d, dist))
    bits.append(dur_str(e['dur']))
    if e.get('km') and e['dur'] and a[0] in ('run', 'walk', 'hike'):
        per = e['dur'] / (e['km'] / (KM_PER_MI if dist == 'mi' else 1.0))
        bits.append('%s /%s' % (pace_str(per), dist))
    sets = e.get('sets') or []
    if sets:
        bits.append('%d set%s' % (sum(int(s.get('sets') or 1) for s in sets), '' if len(sets) == 1 else 's'))
    return ' · '.join(bits)


def detail(e, dist='mi', mass='lb'):
    bits = [time.strftime('%a %b %d %H:%M', time.localtime(e['t']))]
    if e.get('kcal'):
        bits.append('%d kcal' % e['kcal'])
    if e.get('hr'):
        bits.append('♥ %d' % e['hr'])
    if e.get('rpe'):
        bits.append('RPE %s' % e['rpe'])
    bits.append('from Health' if e.get('src') == 'health' else ('✓ in Health' if e.get('synced') else 'not in Health'))
    return ' · '.join(bits)


def set_text(s, mass='lb'):
    name = NODES[s['ex']][0] if s.get('ex') in NODES else s.get('ex', '?')
    if s.get('hold'):
        return '%s: %d s hold' % (name, s['hold'])
    if s.get('kg'):
        w = s['kg'] / (KG_PER_LB if mass == 'lb' else 1.0)
        return '%s: %d × %d @ %g %s' % (name, int(s.get('sets') or 1), s.get('reps', 0), round(w, 1), mass)
    return '%s: %d reps' % (name, s.get('reps', 0))


# ---------------------------------------------------------------- aggregation
def per_day(entries, days=14, now=None, by='disc'):
    """{key: [minutes per day]} for the last `days` days (oldest first) and the day labels."""
    now = time.time() if now is None else now
    d0 = day_start(now) - (days - 1) * 86400
    out = {}
    for e in entries:
        i = int((day_start(e['t']) - d0 + 3600) // 86400)
        if 0 <= i < days:
            k = e[by] if by != 'act' else e['act']
            out.setdefault(k, [0.0] * days)[i] += e['dur'] / 60.0
    labels = [time.strftime('%a', time.localtime(d0 + i * 86400 + 3600))[0] for i in range(days)]
    return out, labels


def per_week(entries, weeks=12, now=None, value='dur', key='act'):
    """{key: [value per week]} for the last `weeks` weeks (oldest first) and week labels."""
    now = time.time() if now is None else now
    w0 = week_start(now) - (weeks - 1) * 7 * 86400
    out = {}
    for e in entries:
        i = int((week_start(e['t']) - w0 + 3600) // (7 * 86400))
        if 0 <= i < weeks:
            v = (e['dur'] / 60.0) if value == 'dur' else (e.get(value) or 0.0)
            out.setdefault(e[key], [0.0] * weeks)[i] += v
    labels = [time.strftime('%d', time.localtime(w0 + i * 7 * 86400 + 3600)).lstrip('0') for i in range(weeks)]
    return out, labels


def streak(entries, now=None):
    """Consecutive active days ending today (or yesterday if nothing yet today)."""
    now = time.time() if now is None else now
    days = set(day_key(e['t']) for e in entries)
    d = day_start(now)
    if day_key(d) not in days:
        d -= 86400
    n = 0
    while day_key(d + 3600) in days:
        n += 1
        d = day_start(d - 3600)
    return n


def week_totals(entries, now=None):
    now = time.time() if now is None else now
    w = week_start(now)
    es = [e for e in entries if e['t'] >= w]
    return {'sessions': len(es), 'minutes': sum(e['dur'] for e in es) / 60.0,
            'kcal': sum(e.get('kcal') or 0 for e in es), 'days': len(set(day_key(e['t']) for e in es)),
            'by_disc': dict((d, sum(e['dur'] for e in es if e['disc'] == d) / 60.0) for d, _ in DISCIPLINES)}


def cardio_records(entries):
    """Longest distance and best pace (s/km, runs ≥ 1 km) per activity."""
    rec = {}
    for e in entries:
        if e['disc'] != 'cardio' or not e.get('km'):
            continue
        r = rec.setdefault(e['act'], {'longest': 0.0, 'best_pace': None, 'total_km': 0.0})
        r['longest'] = max(r['longest'], e['km'])
        r['total_km'] += e['km']
        if e['km'] >= 1 and e['dur']:
            p = e['dur'] / e['km']
            if r['best_pace'] is None or p < r['best_pace']:
                r['best_pace'] = p
    return rec


def lift_history(entries):
    """{lift: [(t, best e1RM that day kg, top set text)]} plus PRs."""
    hist = {}
    for e in entries:
        if e['disc'] != 'strength':
            continue
        best = {}
        for s in e.get('sets') or []:
            if s.get('kg') and s.get('reps'):
                v = e1rm(s['kg'], s['reps'])
                if v > best.get(s['ex'], (0,))[0]:
                    best[s['ex']] = (v, s)
        for ex, (v, s) in best.items():
            hist.setdefault(ex, []).append((e['t'], v, s))
    for ex in hist:
        hist[ex].sort(key=lambda x: x[0])
    return hist


def volume(entries, weeks=12, now=None):
    now = time.time() if now is None else now
    w0 = week_start(now) - (weeks - 1) * 7 * 86400
    out = [0.0] * weeks
    for e in entries:
        if e['disc'] != 'strength':
            continue
        i = int((week_start(e['t']) - w0 + 3600) // (7 * 86400))
        if 0 <= i < weeks:
            out[i] += sum((s.get('kg') or 0) * (s.get('reps') or 0) * int(s.get('sets') or 1) for s in e.get('sets') or [])
    return out


# ---------------------------------------------------------------- calisthenics skill trees
# id: (name, 'reps' | 'hold', target, requires, cue)
NODES = {
    'dead_hang': ('Dead hang', 'hold', 30, [], 'Full grip, shoulders gently engaged. Builds grip and shoulder health.'),
    'scap_pull': ('Scapular pulls', 'reps', 10, [], 'Hang with straight arms and pull the shoulder blades down and back.'),
    'incline_pu': ('Incline push-ups', 'reps', 15, [], 'Hands on a bench or bar, body in one straight line.'),
    'push_up': ('Push-ups', 'reps', 20, ['incline_pu'], 'Chest to a fist above the floor, elbows ~45°, glutes tight.'),
    'plank': ('Plank', 'hold', 60, [], 'Forearms down, ribs tucked, squeeze glutes.'),
    'hollow': ('Hollow hold', 'hold', 30, ['plank'], 'Lower back pressed into the floor, arms overhead.'),
    'side_plank': ('Side plank (each side)', 'hold', 60, ['plank'], 'Stack hips and feet; push the floor away.'),
    'squat': ('Bodyweight squats', 'reps', 30, [], 'Hips below knees, heels down, chest up.'),
    'neg_pull': ('Negative pull-ups', 'reps', 5, ['dead_hang', 'scap_pull'], 'Jump to the top, lower over 5 seconds.'),
    'pull_up': ('Pull-ups', 'reps', 8, ['neg_pull'], 'Dead hang to chin over bar, no kipping.'),
    'pull_up12': ('Pull-ups ×12', 'reps', 12, ['pull_up'], 'Strict reps from a dead hang.'),
    'dip': ('Parallel bar dips', 'reps', 10, ['push_up'], 'Shoulders below elbows at the bottom, lock out on top.'),
    'support': ('Parallel bar support', 'hold', 30, ['plank'], 'Straight arms, shoulders pushed down away from ears.'),
    # muscle-up
    'c2b': ('Chest-to-bar pull-ups', 'reps', 8, ['pull_up12'], 'Pull until the bar touches the chest.'),
    'high_pull': ('Explosive pull-ups (bar to waist)', 'reps', 5, ['c2b'], 'Pull as hard as you can; aim the bar at your hips.'),
    'sb_dip': ('Straight-bar dips', 'reps', 10, ['dip'], 'Lean over the bar, elbows back, full lockout.'),
    'neg_mu': ('Muscle-up negatives', 'reps', 3, ['c2b', 'sb_dip'], 'Start on top of the bar and lower through the transition slowly.'),
    'muscle_up': ('Muscle-up', 'reps', 1, ['high_pull', 'neg_mu'], 'Explosive pull, fast wrists over, press out.'),
    'muscle_up5': ('Muscle-ups ×5', 'reps', 5, ['muscle_up'], 'Clean, unbroken reps.'),
    # handstand push-up
    'pike_pu': ('Pike push-ups', 'reps', 12, ['push_up'], 'Hips high, head goes in front of the hands.'),
    'wall_hs': ('Wall handstand (chest to wall)', 'hold', 60, ['plank'], 'Walk the feet up, body straight, shoulders by the ears.'),
    'el_pike': ('Elevated pike push-ups', 'reps', 10, ['pike_pu'], 'Feet on a box, hips over the shoulders.'),
    'hs_neg': ('Wall HSPU negatives', 'reps', 5, ['el_pike', 'wall_hs'], 'Lower to the head over 4–5 seconds.'),
    'wall_hspu': ('Wall handstand push-ups', 'reps', 5, ['hs_neg'], 'Full range, head to the floor, lock out.'),
    'free_hs': ('Freestanding handstand', 'hold', 30, ['wall_hs'], 'Balance with the fingers; stack wrists, shoulders, hips.'),
    'hspu': ('Freestanding HSPU', 'reps', 1, ['wall_hspu', 'free_hs'], 'Keep the stack as you lower and press.'),
    # front lever
    'tuck_fl': ('Tuck front lever', 'hold', 15, ['pull_up', 'hollow'], 'Straight arms, back flat, knees to chest.'),
    'adv_tuck_fl': ('Advanced tuck front lever', 'hold', 15, ['tuck_fl'], 'Flat back, hips at 90°.'),
    'fl_raise': ('Tuck front lever raises', 'reps', 8, ['tuck_fl'], 'From hang to tuck lever with straight arms.'),
    'one_leg_fl': ('One-leg front lever', 'hold', 10, ['adv_tuck_fl'], 'One leg straight, swap each set.'),
    'straddle_fl': ('Straddle front lever', 'hold', 10, ['one_leg_fl', 'fl_raise'], 'Legs wide and straight, body level.'),
    'front_lever': ('Full front lever', 'hold', 5, ['straddle_fl'], 'Legs together, horizontal from shoulders to toes.'),
    # planche
    'pp_pu': ('Pseudo-planche push-ups', 'reps', 12, ['push_up'], 'Hands by the hips, lean forward, protract.'),
    'frog': ('Frog stand', 'hold', 30, ['push_up'], 'Knees on the elbows, lean until the feet float.'),
    'tuck_pl': ('Tuck planche', 'hold', 15, ['frog', 'pp_pu', 'hollow'], 'Straight arms, round the upper back, knees in.'),
    'adv_tuck_pl': ('Advanced tuck planche', 'hold', 10, ['tuck_pl'], 'Flat back, hips level with the shoulders.'),
    'straddle_pl': ('Straddle planche', 'hold', 5, ['adv_tuck_pl'], 'Legs wide and straight, protract hard.'),
    'planche': ('Full planche', 'hold', 3, ['straddle_pl'], 'Legs together, body parallel to the floor.'),
    # pistol squat
    'split_sq': ('Split squats (each leg)', 'reps', 15, ['squat'], 'Back knee to the floor, front heel down.'),
    'box_pistol': ('Box pistol squats', 'reps', 8, ['split_sq'], 'Sit to a box on one leg, stand without pushing off.'),
    'assist_pistol': ('Assisted pistol squats', 'reps', 8, ['split_sq'], 'Hold a door frame or band lightly.'),
    'pistol': ('Pistol squats (each leg)', 'reps', 5, ['box_pistol', 'assist_pistol'], 'Full depth, free leg straight in front.'),
    'shrimp': ('Shrimp squats', 'reps', 5, ['pistol'], 'Hold the back foot, knee to the floor.'),
    # one-arm push-up
    'diamond': ('Diamond push-ups', 'reps', 15, ['push_up'], 'Hands together under the chest.'),
    'archer_pu': ('Archer push-ups (each side)', 'reps', 8, ['diamond'], 'Shift onto one arm, the other stays straight.'),
    'incline_oap': ('Incline one-arm push-ups', 'reps', 5, ['archer_pu'], 'Hand on a bench, feet wide, hips square.'),
    'oap': ('One-arm push-up', 'reps', 3, ['incline_oap'], 'Feet wide, full range, no rotation.'),
    # human flag
    'vert_flag': ('Vertical flag hold', 'hold', 10, ['pull_up', 'pike_pu'], 'Hold a pole with arms wide, body vertical.'),
    'tuck_flag': ('Tuck human flag', 'hold', 10, ['vert_flag', 'side_plank'], 'Push with the bottom arm, pull with the top.'),
    'straddle_flag': ('Straddle human flag', 'hold', 5, ['tuck_flag'], 'Legs wide, body sideways.'),
    'flag': ('Human flag', 'hold', 3, ['straddle_flag'], 'Legs together, horizontal.'),
    # L-sit
    'tuck_lsit': ('Tuck L-sit', 'hold', 20, ['support', 'hollow'], 'Press down, knees to chest, hips off the floor.'),
    'one_leg_lsit': ('One-leg L-sit', 'hold', 15, ['tuck_lsit'], 'One leg straight out, swap each set.'),
    'lsit': ('L-sit', 'hold', 20, ['one_leg_lsit'], 'Both legs straight and level with the hips.'),
    'vsit': ('V-sit', 'hold', 5, ['lsit'], 'Lean back and lift the straight legs above level.'),
    # one-arm pull-up
    'archer_pull': ('Archer pull-ups (each side)', 'reps', 5, ['pull_up12'], 'Pull to one hand, the other arm stays straight.'),
    'oapu_assist': ('Towel-assisted one-arm pull-ups', 'reps', 3, ['archer_pull'], 'Second hand low on a towel, help only a little.'),
    'oapu_neg': ('One-arm pull-up negatives', 'reps', 3, ['archer_pull'], 'Lower on one arm over 5 seconds.'),
    'oapu': ('One-arm pull-up', 'reps', 1, ['oapu_assist', 'oapu_neg'], 'Dead hang to chin over bar on one arm.'),
}

# id, name, tiers (top = foundation, bottom = goal), blurb
GOALS = [
    ('muscle_up', 'Muscle-up', [['dead_hang', 'scap_pull', 'incline_pu'], ['neg_pull', 'push_up'], ['pull_up', 'dip'],
                                 ['pull_up12'], ['c2b', 'sb_dip'], ['high_pull', 'neg_mu'], ['muscle_up'], ['muscle_up5']],
     'Pull over the bar and press to the top in one move.'),
    ('hspu', 'Handstand push-up', [['incline_pu', 'plank'], ['push_up'], ['pike_pu', 'wall_hs'], ['el_pike'],
                                    ['hs_neg', 'free_hs'], ['wall_hspu'], ['hspu']],
     'Press your whole body overhead, upside down.'),
    ('front_lever', 'Front lever', [['dead_hang', 'scap_pull', 'plank'], ['neg_pull', 'hollow'], ['pull_up'], ['tuck_fl'],
                                     ['adv_tuck_fl', 'fl_raise'], ['one_leg_fl'], ['straddle_fl'], ['front_lever']],
     'Hang horizontal under the bar, face up.'),
    ('planche', 'Planche', [['incline_pu', 'plank'], ['push_up', 'hollow'], ['pp_pu', 'frog'], ['tuck_pl'],
                             ['adv_tuck_pl'], ['straddle_pl'], ['planche']],
     'Balance horizontal on straight arms.'),
    ('pistol', 'Pistol squat', [['squat'], ['split_sq'], ['box_pistol', 'assist_pistol'], ['pistol'], ['shrimp']],
     'A full single-leg squat.'),
    ('oap', 'One-arm push-up', [['incline_pu', 'plank'], ['push_up'], ['diamond'], ['archer_pu'], ['incline_oap'], ['oap']],
     'A strict push-up on one arm.'),
    ('flag', 'Human flag', [['dead_hang', 'scap_pull', 'incline_pu', 'plank'], ['neg_pull', 'push_up', 'side_plank'],
                             ['pull_up', 'pike_pu'], ['vert_flag'], ['tuck_flag'], ['straddle_flag'], ['flag']],
     'Hold your body sideways off a pole.'),
    ('lsit', 'L-sit / V-sit', [['plank', 'incline_pu'], ['hollow', 'support'], ['tuck_lsit'], ['one_leg_lsit'],
                                ['lsit'], ['vsit']],
     'Compression and straight-arm strength.'),
    ('oapu', 'One-arm pull-up', [['dead_hang', 'scap_pull'], ['neg_pull'], ['pull_up'], ['pull_up12'], ['archer_pull'],
                                  ['oapu_assist', 'oapu_neg'], ['oapu']],
     'A strict pull-up on one arm.'),
]
GOAL = dict((g[0], g) for g in GOALS)


def bests(entries):
    """Best reps / hold seconds per skill node across all calisthenics sets."""
    out = {}
    for e in entries:
        for s in e.get('sets') or []:
            ex = s.get('ex')
            if ex in NODES:
                v = s.get('hold') if NODES[ex][1] == 'hold' else s.get('reps')
                if v:
                    out[ex] = max(out.get(ex, 0), v)
    return out


def node_state(nid, best):
    """'mastered' | 'available' | 'locked'. Mastery of a node implies its prerequisites."""
    if best.get(nid, 0) >= NODES[nid][2]:
        return 'mastered'
    if all(node_state(r, best) == 'mastered' for r in NODES[nid][3]):
        return 'available'
    return 'locked'


def tree_progress(goal_id, best):
    nodes = [n for tier in GOAL[goal_id][2] for n in tier]
    states = dict((n, node_state(n, best)) for n in nodes)
    done = sum(1 for s in states.values() if s == 'mastered')
    nxt = sorted([n for n, s in states.items() if s == 'available'],
                 key=lambda n: -min(1.0, best.get(n, 0) / float(NODES[n][2])))
    return {'states': states, 'done': done, 'total': len(nodes), 'next': nxt}


# ---------------------------------------------------------------- Apple Health bridge
SC_LOG = 'PT Health Log'
SC_PULL = 'PT Health Pull'
PULL_MARK = 'PTHEALTH1'
OK_MARK = 'PTHEALTHOK'


def iso(t):
    return datetime.fromtimestamp(t, timezone.utc).astimezone().isoformat(timespec='seconds')


def export_payload(entries):
    ws = []
    for e in entries:
        a = ACT.get(e['act'], ACT['sport'])
        ws.append({'id': e['id'], 'type': a[4], 'start': iso(e['t']), 'end': iso(e['t'] + e['dur']),
                   'minutes': round(e['dur'] / 60.0, 1), 'kcal': int(round(e.get('kcal') or 0)),
                   'km': round(e['km'], 3) if e.get('km') else 0, 'name': summary(e, 'km', 'kg')})
    return json.dumps({'workouts': ws}, separators=(',', ':'))


def run_url(name, text=None, back='pythonista3://'):
    u = 'shortcuts://x-callback-url/run-shortcut?name=%s' % quote(name)
    if text is not None:
        u += '&input=text&text=%s' % quote(text)
    return u + '&x-success=%s&x-cancel=%s&x-error=%s' % (quote(back), quote(back), quote(back))


_NUM = re.compile(r'[-+]?\d[\d,]*\.?\d*')
DATE_FORMATS = ['%Y-%m-%dT%H:%M:%S%z', '%Y-%m-%dT%H:%M%z', '%Y-%m-%dT%H:%M:%S', '%Y-%m-%dT%H:%M',
                '%Y-%m-%d %H:%M:%S', '%Y-%m-%d %H:%M', '%Y-%m-%d',
                '%b %d, %Y at %I:%M %p', '%B %d, %Y at %I:%M %p', '%b %d, %Y, %I:%M %p', '%B %d, %Y %I:%M %p',
                '%d %b %Y at %H:%M', '%d %B %Y at %H:%M', '%m/%d/%y, %I:%M %p', '%m/%d/%Y, %I:%M %p',
                '%m/%d/%y %I:%M %p', '%m/%d/%Y %I:%M %p', '%b %d, %Y', '%B %d, %Y', '%m/%d/%y', '%m/%d/%Y']


def parse_date(s):
    s = (s or '').strip().replace('\u202f', ' ').replace('\u00a0', ' ')
    if not s:
        raise ValueError('empty date')
    if s.endswith('Z'):
        s = s[:-1] + '+00:00'
    s2 = re.sub(r'([+-]\d\d):(\d\d)$', r'\1\2', s)
    for f in DATE_FORMATS:
        try:
            d = datetime.strptime(s2, f)
        except ValueError:
            continue
        return d.timestamp() if d.tzinfo else time.mktime(d.timetuple())
    raise ValueError('unrecognised date "%s"' % s)


def parse_duration(s):
    """Seconds from '1820', '30 min', '1 hr 5 min', '0:30:00', '30:12', '1800 s'."""
    s = (s or '').strip().lower()
    if not s:
        return 0.0
    if re.fullmatch(r'\d+:\d\d(:\d\d)?', s):
        parts = [int(x) for x in s.split(':')]
        return float(parts[0] * 3600 + parts[1] * 60 + (parts[2] if len(parts) > 2 else 0)) if len(parts) == 3 \
            else float(parts[0] * 60 + parts[1])
    total, found = 0.0, False
    for num, unit in re.findall(r'([\d.]+)\s*(h(?:ou)?rs?|h|min(?:ute)?s?|m|s(?:ec(?:ond)?s?)?)\b', s):
        found = True
        v = float(num)
        total += v * (3600 if unit.startswith('h') else 60 if unit.startswith('m') else 1)
    if found:
        return total
    v = float(_NUM.search(s).group().replace(',', ''))
    return v * 60 if v < 300 else v   # a bare small number is minutes, a big one seconds


def parse_qty(s, kind):
    """Number from '412', '412 kcal', '1.7 MJ', '5.1 km', '3.2 mi', '165 lb', '74.8 kg'. Returns kcal/km/kg."""
    s = (s or '').strip().lower().replace(',', '')
    m = _NUM.search(s)
    if not m:
        return None
    v = float(m.group())
    if kind == 'kcal':
        return v * 1000 / 4.184 if 'kj' in s else v
    if kind == 'km':
        if 'mi' in s:
            return v * KM_PER_MI
        if re.search(r'\bm\b', s) and 'km' not in s:
            return v / 1000.0
        return v
    if kind == 'kg':
        return v * KG_PER_LB if ('lb' in s or 'pound' in s) else v
    return v


def parse_pull(text):
    """Parse the PT Health Pull clipboard text. Returns dict(workouts, steps, weights, errors)."""
    out = {'workouts': [], 'steps': {}, 'weights': [], 'errors': []}
    lines = (text or '').replace('\r', '\n').split('\n')
    for ln in lines:
        ln = ln.strip()
        if not ln or ln.startswith(PULL_MARK):
            continue
        f = [x.strip() for x in ln.split('|')]
        try:
            if f[0].upper() == 'W' and len(f) >= 4:
                name = f[1]
                act = BY_HEALTH.get(name.lower())
                if act is None:
                    low = name.lower()
                    act = next((v for k, v in BY_HEALTH.items() if k in low), 'sport')
                out['workouts'].append({'act': act, 'health_type': name, 't': parse_date(f[2]),
                                        'dur': parse_duration(f[3]),
                                        'kcal': parse_qty(f[4], 'kcal') if len(f) > 4 and f[4] else None,
                                        'km': parse_qty(f[5], 'km') if len(f) > 5 and f[5] else None})
            elif f[0].upper() == 'S' and len(f) >= 3:
                out['steps'][day_key(parse_date(f[1]) + 1)] = int(parse_qty(f[2], 'n') or 0)
            elif f[0].upper() == 'B' and len(f) >= 3:
                out['weights'].append((parse_date(f[1]), parse_qty(f[2], 'kg')))
            else:
                out['errors'].append(ln[:60])
        except (ValueError, AttributeError, IndexError) as ex:
            out['errors'].append('%s (%s)' % (ln[:50], ex))
    return out


def merge_pull(entries, pulled, kg=70.0):
    """Add Health workouts that aren't already logged (same discipline within 3 minutes)."""
    added = matched = 0
    for w in pulled['workouts']:
        disc = ACT.get(w['act'], ACT['sport'])[2]
        dup = None
        for e in entries:
            if e['disc'] == disc and abs(e['t'] - w['t']) < 180:
                dup = e
                break
        if dup is not None:
            if dup.get('src') == 'app':
                dup['synced'] = True
            matched += 1
            continue
        e = entry(w['act'], w['t'], (w['dur'] or 0) / 60.0, km=w.get('km'), kcal=w.get('kcal'), kg=kg, src='health')
        e['health_type'] = w.get('health_type')
        entries.append(e)
        added += 1
    entries.sort(key=lambda e: e['t'])
    return added, matched


HEALTH_SETUP = """Apple Health needs two shortcuts (Pythonista can't reach HealthKit itself;
Shortcuts can). Build them once in the Shortcuts app; the names must match.

1) "PT Health Log": writes workouts from this app into Health
   • Get Dictionary from [Shortcut Input]
   • Get Dictionary Value "workouts" from Dictionary
   • Repeat with Each item in Dictionary Value:
       – Get Dictionary Value "type", "start", "minutes", "kcal", "km"
         from Repeat Item (one action each)
       – Log Workout: Type = type, Start Date = start,
         Duration = minutes (minutes), Energy = kcal (kcal),
         Distance = km (km; leave empty when 0)
       (if Type won't take a variable, pick a fixed type or use
        "If type is Running…" branches)
   • Copy "PTHEALTHOK" to Clipboard
   Allow Health access when Shortcuts asks.

2) "PT Health Pull": reads recent Health data into this app
   • Find Health Samples where Type is Workouts and
     Start Date is in the last 30 days (sort by Start Date)
   • Repeat with Each:
       – Text: W|[Workout Type]|[Start Date]|[Duration]|[Active Energy]|[Distance]
         (tap Start Date → Date Format ISO 8601)
   • Combine Repeat Results with New Lines → set variable Workouts
   • (optional) Find Health Samples Steps, last 30 days, Group By Day;
     Repeat: Text S|[Start Date]|[Value] → variable Steps
   • (optional) Find Health Samples Weight, Limit 1, latest first;
     Text B|[Start Date]|[Value] → variable Weight
   • Text:  PTHEALTH1 then new lines with Workouts, Steps, Weight
   • Copy to Clipboard

Then use Pull / Send in this tab. After a shortcut finishes,
Shortcuts returns to Pythonista and the app reads the clipboard
by itself (or tap "Import clipboard").
"""
