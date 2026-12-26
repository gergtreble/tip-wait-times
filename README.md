# Sheffield tip wait times in Home Assistant

Veolia Sheffield publishes [live wait times](https://www.sheffield.veolia.co.uk/hwrc-wait-times) for the city's five household waste recycling centres. This gets them into Home Assistant as sensors, using an always-on Mac and ordinary Safari.

**Status, 26 December 2026:** working. The scheduled job delivered a reading about every 15 minutes through opening hours on 25 December and again on the morning of 26 December, and the sensors went unavailable about 40 minutes after the last one. All of those scheduled readings were 0 minutes, probably because the tips were shut for Christmas. Non-zero numbers have been checked from a run by hand, but not yet from the schedule.

## How it works

```
Every 15 minutes, in opening hours
  Mac: LaunchAgent runs a Python script
    -> opens the page in its own Safari window
    -> reads the visible text and closes the window
    -> posts five numbers to a Home Assistant webhook
  Home Assistant: automation checks and stores the numbers
    -> five sensors, unavailable once the reading is 40 minutes old
```

## Why it needs a real browser

The page loads its numbers from a small JSON feed, so a REST or Scrape sensor looked like the obvious choice. We tried these first:

| Attempt | Result |
|---|---|
| Home Assistant's Scrape integration, on the page and on the feed | Cloudflare "you have been blocked" page |
| Plain `curl` to the feed | HTTP 403, same block page |
| Safari on a Mac, opened normally | Page loads and shows the numbers |

## Please be considerate

The site blocks simple automated requests, so this is something to use lightly, for yourself, and at your own risk. We didn't check Veolia's terms of use.

- It uses an unmodified browser: no disguise, no copied cookies and no solving of challenges.
- It makes one visit every 15 minutes, only in opening hours, with no retries.
- If a block page appears, it stops until the next day.

If Veolia ever offers an open feed, use that instead.

## What you need

- A Mac that stays on and logged in to its desktop. This was built on a virtual machine running macOS 15.8 with Safari 18.6.
- Python 3.9 or later at `/usr/bin/python3`, which comes with Apple's Command Line Tools. No extra packages are needed.
- Home Assistant on the same local network. This was built on version 2026.12.

## Setup

### 1. Home Assistant

Create these helpers under Settings > Devices & services > Helpers:

| Type | Names | Settings |
|---|---|---|
| Number | Tip raw Beighton, Tip raw Blackstock, Tip raw Shirecliffe, Tip raw Deepcar, Tip raw High Green | Minimum 0, maximum 600, step 1, unit `min` |
| Date and/or time | Tip times last read | Date and time |

Make a webhook ID with `openssl rand -hex 16`. Treat it like a password. Then create an automation from [automation.yaml](home-assistant/automation.yaml) with your ID in it.

Create a **Template > Sensor** helper for each tip. For Beighton:

- **Name:** Tip wait Beighton
- **State:** `{{ states('input_number.tip_raw_beighton') | int }}`
- **Unit:** `min`, **device class:** Duration, **state class:** Measurement
- **Availability** (under advanced options):

```jinja
{{ has_value('input_number.tip_raw_beighton')
   and (now().timestamp() - (state_attr('input_datetime.tip_times_last_read', 'timestamp') or 0)) < 2400 }}
```

Repeat for `blackstock`, `shirecliffe`, `deepcar` and `high_green`. The availability rule matters because the page can carry on showing numbers after the tips close.

### 2. The Mac

From a copy of this repository:

```sh
mkdir -p ~/tip-wait-times ~/Library/LaunchAgents
cp mac/tip_wait_times.py ~/tip-wait-times/
cp mac/config.example.json ~/tip-wait-times/config.json
chmod 600 ~/tip-wait-times/config.json
sed "s/YOUR_USERNAME/$(whoami)/" mac/local.tip-wait-times.plist > ~/Library/LaunchAgents/local.tip-wait-times.plist
```

Edit `~/tip-wait-times/config.json` with your webhook ID, and your Home Assistant address if it isn't `homeassistant.local`.

### 3. Turn it on and allow Safari

Stay at the Mac's screen for this step:

```sh
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/local.tip-wait-times.plist
touch ~/tip-wait-times/run-once
launchctl kickstart gui/$(id -u)/local.tip-wait-times
```

macOS should ask for permission to control Safari. Click **Allow** within 10 minutes, while the script is still waiting. An earlier version gave up after 30 seconds, and clicking after that didn't count.

The `run-once` file allows a single run outside opening hours. Do this test while the tips are open, or you may only get "NO DATA".

### 4. Check it

```sh
tail ~/tip-wait-times/tip_wait_times.log
```

A good run logs `sent (HTTP 200)` and the five numbers. Compare them with the sensors, because Home Assistant answers 200 even if the automation ignores the data.

To turn it off:

```sh
launchctl bootout gui/$(id -u)/local.tip-wait-times
rm ~/Library/LaunchAgents/local.tip-wait-times.plist
```

## Good to know

- **What the number means:** Veolia labels it "Estimated delay" but describes it as the "average time people are spending on site". It may include unloading as well as queuing.
- **One missing tip stops the lot:** if any tip has no number, nothing is sent for the other four either.
- **Holidays:** the script takes its hours from the page, which showed only standard winter hours. It doesn't know about Christmas closures. On 25 December it recorded 0 minutes for every tip, so a 0 can mean closed as well as no wait.
- **Locked screen:** reading by hand worked with the screen locked. The scheduled job hasn't been tested that way.
- **Page changes:** the script reads the visible text, so a redesign could break it. It logs an error and sends nothing rather than guessing.

## Using it for another page

In `tip_wait_times.py`, change `URL`, `MARKER`, `SITES`, `DEFAULT_HOURS` and the pattern in `parse()`. Then match the names in the automation and helpers.

## Files

- [mac/tip_wait_times.py](mac/tip_wait_times.py): reads the page and sends the numbers
- [mac/local.tip-wait-times.plist](mac/local.tip-wait-times.plist): the 15-minute schedule
- [mac/config.example.json](mac/config.example.json): template for the private webhook address
- [home-assistant/automation.yaml](home-assistant/automation.yaml): receives the numbers
