"""Room 304 guided measurement tool. Standalone; does not change Arduino firmware.

Run from the repository root (after stopping the Python bridge and Serial Monitor):
  python "room304 classroom calibration.py"

Requires pyserial, already used by the bridge. Reads the normal DATA protocol only.
No cloud credentials are needed or transmitted. Writes measurements under data/calibration/.
"""
from __future__ import annotations

import csv
from datetime import datetime, timezone
import os
from pathlib import Path
import statistics
import time

HEADER = ('phase', 'timestamp_utc', 'temp_c', 'humidity_percent', 'light_adc',
          'sound_span', 'door_open', 'expected_empty', 'alert_code', 'pir_motion')

PHASES = [
    ('quiet', 30, 'Keep voices and movement low. This measures microphone background noise.'),
    ('talking', 30, 'Speak continuously 5-10 cm from the microphone.'),
    ('clapping', 20, 'Clap repeatedly near the microphone (do not strike the module).'),
    ('lights_on', 20, 'Expose the photoresistor to the normal classroom lights ON.'),
    ('lights_off', 20, 'Turn the classroom lights OFF if authorized, or dim the sensor; record which.'),
    ('pir_walk', 20, 'Walk in front of the PIR sensor.'),
    ('pir_still', 60, 'Leave the PIR field of view without movement; its output may hold HIGH.'),
    ('reed_near', 15, 'Place the reed magnet next to its reed switch.'),
    ('reed_away', 15, 'Move the reed magnet away from its switch.'),
]


def median(values):
    return statistics.median(values) if values else None


def percentile(values, percentage):
    if not values:
        return None
    ordered = sorted(values)
    idx = int(round((len(ordered) - 1) * percentage / 100))
    return ordered[max(0, min(len(ordered) - 1, idx))]


def parse(line):
    """Parse real firmware lines; ignore INFO / diagnostic sketch output."""
    row = next(csv.reader([line.strip()])) if line else []
    if len(row) != 9 or row[0] != 'DATA':
        return None
    try:
        t = float(row[1])
        h = float(row[2])
        light, sound, door, expected, alert, pir = map(int, row[3:])
        if not (0 <= light <= 1023 and 0 <= sound <= 1023):
            return None
        if any(v not in (0, 1) for v in (door, expected, pir)):
            return None
        if alert not in (0, 1, 2, 3):
            return None
        return (t, h, light, sound, door, expected, alert, pir)
    except ValueError:
        return None


def analyze(dataset, dim_is_real_lights_off=False):
    by_phase = {phase: [row for row in dataset if row['phase'] == phase] for phase, _, _ in PHASES}
    lines = []
    lines.append('ROOM 304: CALIBRATION RESULTS / RECOMMENDATIONS')
    lines.append('These are relative Arduino readings, not calibrated dB, lux or occupancy counts.')
    lines.append('No firmware settings have been changed by this tool.\n')
    for phase, _, _ in PHASES:
        rows = by_phase[phase]
        if not rows:
            lines.append(f'{phase}: NO DATA')
            continue
        lines.append(f'{phase}: n={len(rows)}, light median={median([r["light_adc"] for r in rows])}, '
                     f'sound median={median([r["sound_span"] for r in rows])}, '
                     f'sound peak={max(r["sound_span"] for r in rows)}, '
                     f'PIR values={sorted({r["pir_motion"] for r in rows})}, '
                     f'door values={sorted({r["door_open"] for r in rows})}')
    lines.append('\nSOUND SENSOR')
    q = [r['sound_span'] for r in by_phase['quiet']]
    active = [r['sound_span'] for phase in ('talking', 'clapping') for r in by_phase[phase]]
    if len(q) >= 5 and len(active) >= 5:
        baseline90 = percentile(q, 90)
        active50 = median(active)
        active75 = percentile(active, 75)
        candidate = max(baseline90 + 2, int(round(baseline90 * 1.5)))
        detection_fraction = sum(s > candidate for s in active) / len(active)
        lines.append(f'Quiet 90th percentile={baseline90}; active median={active50}; '
                     f'active 75th percentile={active75}; test threshold={candidate}; '
                     f'active detection={detection_fraction:.0%}.')
        if active50 >= baseline90 + 4 and detection_fraction >= .6:
            lines.append(f'PROVISIONAL: SOUND_ACTIVITY_THRESHOLD = {candidate};')
            lines.append('Validate against another quiet and talking run before committing.')
        else:
            lines.append('FAIL / INCONCLUSIVE: quiet and active microphone values overlap too much.')
            lines.append('Do NOT lower the threshold just to force detections; check AO -> A1, '
                         'module power, ground, and test AO raw signal.')
            lines.append('Keep PIR + reed evidence for the core occupancy-proxy demonstration.')
    else:
        lines.append('Need >=5 DATA samples in quiet and in active sound tests to recommend a threshold.')

    lines.append('\nLIGHT SENSOR')
    on = [r['light_adc'] for r in by_phase['lights_on']]
    off = [r['light_adc'] for r in by_phase['lights_off']]
    if len(on) >= 5 and len(off) >= 5:
        bright, dim = median(on), median(off)
        lines.append(f'Lights ON median={bright}; lights OFF/dim median={dim}.')
        if abs(bright-dim) >= 20:
            threshold = int(round((bright + dim)/2))
            direction = 'true' if bright > dim else 'false'
            lines.append(f'PROVISIONAL: LIGHT_BRIGHT_IS_HIGH = {direction};')
            lines.append(f'PROVISIONAL: LIGHT_BRIGHT_THRESHOLD = {threshold};')
            if not dim_is_real_lights_off:
                lines.append('CAUTION: if you used a covered sensor instead of real lights OFF, '
                             'this threshold is only a demo proxy, not a validated room-light threshold.')
        else:
            lines.append('FAIL / INCONCLUSIVE: brightness contrast <20 ADC steps; move sensor, '
                         'inspect wiring, or retest different light states.')
    else:
        lines.append('Need >=5 DATA samples in both ON and OFF/dim conditions.')
    lines.append('\nMOTION AND DOOR')
    pir_walk = [r['pir_motion'] for r in by_phase['pir_walk']]
    pir_still = [r['pir_motion'] for r in by_phase['pir_still']]
    if pir_walk:
        lines.append(f'PIR walk has HIGH: {1 in pir_walk}.')
    if pir_still:
        lines.append(f'PIR still has LOW: {0 in pir_still}. '
                     'An always-HIGH value can be due to module hold/retrigger delay; wait and repeat.')
    reed_near = [r['door_open'] for r in by_phase['reed_near']]
    reed_away = [r['door_open'] for r in by_phase['reed_away']]
    if reed_near and reed_away:
        lines.append(f'Reed near magnet median={median(reed_near)}, away={median(reed_away)}; '
                     'expected with current firmware: near=0, away=1.')
    temps = [r['temp_c'] for r in dataset if r['temp_c'] == r['temp_c']]
    hums = [r['humidity_percent'] for r in dataset if r['humidity_percent'] == r['humidity_percent']]
    lines.append('\nTEMPERATURE / HUMIDITY')
    if temps and hums:
        lines.append(f'Median temperature={median(temps):.1f} C, humidity={median(hums):.1f}%.')
    lines.append('Keep current project starting bounds 18-28 C and 30-70% RH until '
                 'you compare against a reference instrument. DHT11 is not a precision calibrator.')
    lines.append('\nFINAL')
    lines.append('Copy only verified settings into firmware/Room304/config.h, rebuild and upload.')
    lines.append('Then close PlatformIO Monitor, restart python -m bridge.runner and verify ' 
                 'ThingSpeak -> hosted /api/live timestamps. Do not commit secrets.')
    return '\n'.join(lines) + '\n'


def main():
    try:
        import serial
    except ImportError:
        print('Install project requirements first: python -m pip install -r requirements.txt')
        return 2
    port = os.getenv('ROOM304_PORT', 'COM3')
    baud = int(os.getenv('ROOM304_BAUD', '9600'))
    root = Path.cwd()
    output = root / 'data' / 'calibration'
    output.mkdir(parents=True, exist_ok=True)
    slug = datetime.now().strftime('%Y%m%d_%H%M%S')
    csv_file = output / f'Room 304 calibration {slug}.csv'
    summary_file = output / f'Room 304 calibration {slug}.txt'
    print('Room 304 guided calibration | Normal Room304 firmware required')
    print('Stop Python bridge and Serial Monitor so COM3 is free. No settings are modified.')
    print(f'Connecting to {port} @ {baud}...')
    rows = []
    try:
        with serial.Serial(port, baudrate=baud, timeout=2) as device:
            print('USB serial open. Waiting for Arduino reset...')
            time.sleep(3)
            for phase, seconds, instruction in PHASES:
                print(f'\n[{phase}] {instruction}')
                input('Prepare condition, then press ENTER to record > ')
                collected = 0
                begin = time.monotonic()
                while time.monotonic() - begin < seconds:
                    data = parse(device.readline().decode('utf-8', errors='replace'))
                    if data is None:
                        continue
                    row = dict(zip(HEADER, [phase, datetime.now(timezone.utc).isoformat(), *data]))
                    rows.append(row)
                    collected += 1
                    print(f'  #{collected:02d} temp={row["temp_c"]:.1f}C '
                          f'hum={row["humidity_percent"]:.1f}% light={row["light_adc"]} '
                          f'sound={row["sound_span"]} PIR={row["pir_motion"]} '
                          f'door={row["door_open"]}')
                print(f'Captured {collected} measurements.')
    except serial.SerialException as error:
        print(f'Serial error: {error}. Ensure correct port and close Serial Monitor/bridge.')
        return 1
    except KeyboardInterrupt:
        print('\nInterrupted. Saving captured data.')
    if rows:
        with csv_file.open('w', encoding='utf-8', newline='') as f:
            writer = csv.DictWriter(f, fieldnames=HEADER)
            writer.writeheader()
            writer.writerows(rows)
        print('\nDid you actually turn classroom lights OFF for the lights_off phase?')
        dim_is_real_lights_off = input('Type yes only if lights were actually OFF: ').strip().lower() == 'yes'
        report = analyze(rows, dim_is_real_lights_off)
        summary_file.write_text(report, encoding='utf-8')
        print('\n'+report)
        print(f'Raw readings: {csv_file}\nRecommendations: {summary_file}')
    else:
        print('No normal DATA readings. Restore Room304 firmware and confirm 9600 baud.')
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
