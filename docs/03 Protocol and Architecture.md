# Protocol and architecture

![System architecture](../assets/system%20architecture.png)

## Serial protocol

At 9600 baud, the UNO periodically emits:

```text
INFO,Room304 ready; PIR enabled on D7
INFO,DATA,temp,humidity,light,sound_span,door_open,expected_empty,alert,pir
DATA,21.7,32.0,635,2,1,0,0,1
```

The last line is an **illustrative structure** consistent with a previously observed integration reading. The comma-separated values map to eight fields: temperature °C, relative humidity %, light ADC, sound span, door-open binary, expected-empty binary, alert code and PIR motion binary.

The Python protocol parser rejects malformed or out-of-range records. A missing DHT value is encoded as `nan` with alert code 3. Numeric brightness is a sensor-specific 0–1023 analog value; it is not lux.

## Cloud fields

| ThingSpeak field | Column | Meaning |
|:--|:--|:--|
| Field 1 | `temperature_c` | Temperature in °C |
| Field 2 | `humidity_percent` | Relative humidity in % |
| Field 3 | `light` | Relative ambient light ADC |
| Field 4 | `sound_span` | Peak-to-peak analog amplitude |
| Field 5 | `door_open` | Reed input state, 0 or 1 |
| Field 6 | `expected_empty` | Operator-selected state, 0 or 1 |
| Field 7 | `alert_code` | 0 normal, 1 comfort, 2 possible lighting waste, 3 DHT fault |
| Field 8 | `pir_motion` | PIR digital output, 0 or 1 |

## Timing and display

- The Arduino reports approximately every 2.5 seconds, with non-blocking sound sampling in 250 ms windows. The bridge validates each `DATA` record and logs every accepted record to CSV with a local UTC receipt timestamp.
- With a write key configured, the bridge posts the next eligible record to ThingSpeak after waiting at least 16 seconds from the previous attempt's completion, including failures. With regular serial reports and a fast upload, this is about one write every 17.5 seconds. That is roughly 1.8 million writes per 365 days for one continuously running bridge. The ThingSpeak free tier permits one write per channel every 15 seconds and 3 million messages per year. [MathWorks API limits](https://www.mathworks.com/help/thingspeak/channel-control.html) · [ThingSpeak licensing FAQ](https://thingspeak.mathworks.com/files/LicenseSpecsAndFAQ.pdf)
- Flask shares a 3-second cache for the newest 100 ThingSpeak entries across viewers of the hosted worker. Failed reads are cached for 10 seconds. ThingSpeak caches responses over 100 entries for five minutes, so Flask caches the 800-entry archive separately for five minutes and uses it only to fill rows older than the recent feed. Overview still returns up to 160 readings, and Data History and cloud CSV export return up to 800. [MathWorks API caching](https://www.mathworks.com/help/thingspeak/channel-control.html)
- A visible hosted Overview or Test page polls `/api/live?recent=1` two seconds after the preceding request completes. History uses `/api/live` every five seconds after completion, and local CSV polling also uses five seconds. Hidden tabs pause polling. Hosted ThingSpeak status comes from the live response.
- Each cloud row uses ThingSpeak's `created_at` as `timestamp_utc`. The displayed sample time stays attached to that row. Flask calculates sample age from UTC, and the browser advances that age with elapsed time. Cloud data is stale at 30 seconds, and local data at 20 seconds. The dashboard labels retained readings as stale immediately when an update fails.

In steady state, one visible Overview viewer typically triggers an upstream read every four seconds. The worker can make at most about 20 recent reads per minute across viewers, plus up to one archive read every five minutes when archive reads succeed. With regular 17.5-second writes and negligible request times, a sustained sensor change reaches the Overview in about 11 seconds on average and up to about 22 seconds for a single viewer. Network time, retries and a cold Render worker can add delay. These are timing estimates for steady operation.

## Alert logic

The `expected_empty` button is an operator-set expectation. A possible lighting-waste warning requires all of the following: expected-empty mode, sufficiently bright readings, and no recorded activity during the configured quiet interval (default 30 minutes). Activity clues can include sound above a threshold, PIR output or a reed-state change. The system intentionally does not infer confirmed human occupancy.

Comfort alerts use upper/lower temperature and humidity values in `config.h`; hardware faults take precedence over other alerts. Local LEDs/buzzer operate on the Arduino even if the cloud service is unavailable.
