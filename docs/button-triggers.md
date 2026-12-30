# 🎛️ Button Events

Physical button presses on Wiser by Feller managed buttons are exposed in Home
Assistant in two ways:

1. **Button event entities (`event.*`)** — one entity per managed button with
   device class `button` and standard Home Assistant 2026.12+ button event types:
   - `click` → `single_press`
   - `press` → `long_press_start`
   - `release` → `long_press_end`
   Entities are created and removed dynamically when buttons are registered or
   unregistered via `wiser_by_feller.register_button`,
   `wiser_by_feller.unregister_button`, or `wiser_by_feller.find_button` (with
   `register_unmanaged: true`).
2. **Legacy bus event (`wiser_by_feller_button_event`)** — kept for backwards
   compatibility with existing event-trigger automations, carrying the raw
   gateway event name (`click`, `press`, `release`).

> [!NOTE]
> Button events are emitted natively on **Generation B** gateways, starting with
> µGateway firmware **≥ 6.0.41**. On older devices you can produce the same
> events with a small gateway script — see
> [Button presses on Generation A gateways](button-triggers-v5.md).

## Event entity trigger (recommended)

With Home Assistant 2026.12+, you can target the button's `event.*` entity using
the standard `button.pressed` / `button.held` / `button.hold_ended` triggers (or
`event.received` on earlier versions):

```yaml
automation:
  - alias: "Scene button toggles lamp"
    triggers:
      - trigger: button.pressed
        target:
          entity_id: event.living_room_switch_button_0
    actions:
      - action: light.toggle
        target:
          entity_id: light.lamp
```

The entity's `event_type` attribute reports `single_press`, `long_press_start`,
or `long_press_end`, and its extra attributes include `button_id` and `type`
(for example `up`, `down`, `scene`, `toggle`).

## The legacy bus event

Every press fires `wiser_by_feller_button_event` with this data:

| Field | Description                                                                                                   |
|---|---------------------------------------------------------------------------------------------------------------|
| `button_id` | Numeric button id (unique per µGateway)                                                                       |
| `event` | `click` (short press), `press` (long press / held), `release`                                                 |
| `type` | Button function, e.g. `up`, `down`, `scene`, `toggle`                                                         |
| `config_entry_id` | The µGateway the press came from (only relevant if you have mutliple gateways with overlapping IDs connected) |

For example, a short press of the down half of a dimmer switch fires:

```yaml
event_type: wiser_by_feller_button_event
data:
  config_entry_id: HCEYM5XWKREX274PYPHYHYP6N2
  button_id: 53
  event: click
  type: down
```

## Finding a button's id

You need the `button_id` to write an automation. Two ways to get it:

- **Settings → Tools → Events:** listen to `wiser_by_feller_button_event` and
  press the physical button. The fired event shows the exact `button_id`,
  `event` and `type` — ready to copy into your automation (only for managed buttons, see [LED Control documentation](led-control.md#%EF%B8%8F-registering-buttons) for details).
- **Find Button action:** call the `wiser_by_feller.find_button` action
  (Tools → Actions). All button LEDs start flashing; press the one you
  want and the action returns its `button_id` (plus device, channel and label
  info) so you can confirm exactly which physical button it is. If the button is
  not yet managed by the gateway, enable **Register unmanaged button**
  (`register_unmanaged: true`) to register it in the same call.

> [!NOTE]
> Button ids are only unique per µGateway. If you run more than one gateway, and the same button ID is in use in both 
> systems, add `config_entry_id` to the `event_data` to disambiguate.

## Example automations

React to any press of a button (any interaction):

```yaml
automation:
  - alias: "Scene button toggles lamp"
    triggers:
      - trigger: event
        event_type: wiser_by_feller_button_event
        event_data:
          button_id: 53
          event: click
    actions:
      - action: light.toggle
        target:
          entity_id: light.lamp
```

For an up/down rocker (one button id that reports the half via `type`), this
dims while the **down** half is held:

```yaml
automation:
  - alias: "Dim hallway light while holding down"
    triggers:
      - trigger: event
        event_type: wiser_by_feller_button_event
        event_data:
          button_id: 53
          event: press
          type: down
    actions:
      - action: light.turn_on
        target:
          entity_id: light.hallway
        data:
          brightness_step_pct: -10
```

> [!TIP]
> Only the `event_data` fields you list have to match. Match `button_id` alone to
> react to *any* press of a button, then add `event` (and `type` for direction)
> to narrow it down.

> [!TIP]
> To also make the button's LED reflect the state of the light it controls, see
> [Control a non-Wiser light with a Wiser button](use-cases.md#%EF%B8%8F-control-a-non-wiser-light-with-a-wiser-button).
