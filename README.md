# textbee for Home Assistant

Send and receive SMS in Home Assistant through your own Android phone with [textbee](https://textbee.dev).

textbee is an open source SMS gateway. The textbee app on an Android phone sends and receives the messages. This integration talks to the textbee API, so Home Assistant can send an SMS from an automation and react to SMS that reach the phone.

## Features

- **Send SMS** with the `textbee.send_sms` action, to one or more numbers, from the SIM you choose.
- **Notify entity** for the standard `notify.send_message` action, when you set default recipients.
- **Received SMS** fire the `textbee_sms_received` event, so any automation can react to them.
- **Last received SMS** sensor with the sender and the text.
- One entry per phone. Add the integration again to use more phones.
- Works with textbee cloud and with a self-hosted textbee server.

## Requirements

- Home Assistant 2026.3 or newer.
- A textbee account and the textbee app on an Android phone, signed in to that account. Get started at [textbee.dev](https://textbee.dev).
- An API key from the textbee dashboard.
- To receive SMS: turn on **Receive SMS** in the textbee app on the phone.

## Installation

### HACS

textbee is in the HACS default list.

[![Open your Home Assistant instance and open this repository in HACS.](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=textbee&repository=ha-textbee&category=integration)

1. In Home Assistant, open **HACS**.
2. Search for **textbee** and download it.
3. Restart Home Assistant.

If HACS does not find textbee, add it as a custom repository: open the menu (three dots, top right), select **Custom repositories**, enter `https://github.com/textbee/ha-textbee` and select the type **Integration**. Then search again.

### Manual

1. Download the latest release.
2. Copy the folder `custom_components/textbee` into the `custom_components` folder of your Home Assistant configuration.
3. Restart Home Assistant.

## Setup

1. Go to **Settings** > **Devices & services** > **Add integration** and select **textbee**.
2. Enter your API key. You find it in the textbee dashboard at [app.textbee.dev](https://app.textbee.dev).
3. Choose the phone this entry sends and receives with.

Home Assistant checks the key with the textbee API before it saves the entry.

## Options

Open the integration and select **Configure** to change the options.

| Option | Default | What it does |
| --- | --- | --- |
| Receive SMS | On | Checks textbee for new SMS on this phone. Turn it off if you only send. |
| Check for new SMS every | 60 s | Time between checks, from 30 to 600 seconds. |
| Default recipients | Empty | Phone numbers for the notify entity. Leave empty and no notify entity is created. |

## Send an SMS

Use the `textbee.send_sms` action. In the automation editor, pick the phone in the **Device** field. In YAML, the field holds the config entry id.

```yaml
action: textbee.send_sms
data:
  config_entry_id: 01JEXAMPLE0000000000000000
  recipients:
    - "+15555550123"
    - "+15555550124"
  message: "The garage door is open."
  sim_slot: 1
```

| Field | Required | Description |
| --- | --- | --- |
| `config_entry_id` | Yes | The textbee entry of the phone that sends. |
| `recipients` | Yes | A list of phone numbers, or one string with numbers separated by commas. Use the international format, for example `+15555550123`. Put each number in quotes in YAML. |
| `message` | Yes | The text of the SMS. |
| `sim_slot` | No | `1` for SIM 1, `2` for SIM 2. Leave it out to use the default SIM of the phone. |

Each recipient counts as one message on your textbee plan.

Phone numbers must be text. Without quotes, YAML reads `+15555550123` as the number 15555550123 and drops the plus, so the action refuses it. A template that returns only a number has the same problem. Return a list instead, for example `"{{ [trigger.event.data.sender] }}"`.

The action can return the result. Add `response_variable` to use it:

```yaml
action: textbee.send_sms
data:
  config_entry_id: 01JEXAMPLE0000000000000000
  recipients: "+15555550123"
  message: "Test"
response_variable: sms
```

`sms.sms_batch_id` then holds the textbee batch id. You can look the batch up in the textbee dashboard.

If textbee does not accept the SMS, the action fails with the reason textbee gives, for example a used up daily limit. The integration does not retry a failed send. Every call sends a new idempotency key, so textbee never sends the same request twice.

If the connection breaks during a send, the SMS may already be on its way. The error then says so. Check the textbee dashboard before you send again.

## Notify entity

Set **Default recipients** in the options. The integration then adds a notify entity, for example `notify.pixel_8`. It sends to all default recipients.

```yaml
action: notify.send_message
target:
  entity_id: notify.pixel_8
data:
  title: "Alarm"
  message: "Smoke detected in the kitchen."
```

The title, when you give one, is put on its own line before the message.

## Received SMS

With **Receive SMS** on, every new SMS on the phone fires the `textbee_sms_received` event. SMS that were on the account before you set up the integration never fire an event. SMS that arrive while Home Assistant is off fire when it starts again. An SMS that reaches textbee more than 24 hours after the phone received it (for example, the phone was offline for a day) may not fire.

Limit: a message that shows up in textbee more than 2 minutes after a newer one, or that has an unreadable time, does not fire an event.

| Event data | Example | Description |
| --- | --- | --- |
| `sender` | `+15555550123` | Number of the sender. |
| `message` | `STATUS` | Text of the SMS. Empty when the message is end to end encrypted. |
| `received_at` | `2026-12-07T10:15:00.000Z` | When the phone received the SMS. |
| `sim_slot` | `1` | SIM that received it: 1 for SIM 1. Empty when the app does not report it. |
| `sim_carrier` | `Example Mobile` | Carrier of that SIM. |
| `sim_name` | `Work` | Name of that SIM on the phone. |
| `message_id` | `6754...` | textbee message id. |
| `encrypted` | `false` | True when the text is end to end encrypted. |
| `device_id` | `a1b2...` | Home Assistant device id of the phone. |
| `textbee_device_id` | `6750...` | textbee device id of the phone. |
| `config_entry_id` | `01JE...` | The textbee entry. |

### Example: reply to a keyword

```yaml
alias: Reply with the alarm state
triggers:
  - trigger: event
    event_type: textbee_sms_received
    event_data:
      sender: "+15555550123"
conditions:
  - condition: template
    value_template: "{{ trigger.event.data.message | trim | upper == 'STATUS' }}"
actions:
  - action: textbee.send_sms
    data:
      config_entry_id: "{{ trigger.event.data.config_entry_id }}"
      recipients: "{{ [trigger.event.data.sender] }}"
      message: "Alarm is {{ states('alarm_control_panel.home') }}."
```

### Example: show every SMS as a notification

```yaml
alias: Show received SMS
triggers:
  - trigger: event
    event_type: textbee_sms_received
actions:
  - action: persistent_notification.create
    data:
      title: "SMS from {{ trigger.event.data.sender }}"
      message: "{{ trigger.event.data.message }}"
```

### Last received SMS sensor

The sensor, for example `sensor.pixel_8_last_received_sms`, shows when the last SMS arrived. Its attributes hold `sender`, `message`, `message_id` and `sim_slot`. The message text is not stored in the recorder history.

## Self-hosted textbee

If you run your own textbee server, open **Advanced options** in the setup form and enter the API base URL of your server, including `/api/v1`. For example: `https://sms.example.com/api/v1`.

Receiving SMS uses the `GET /gateway/messages` endpoint. Your server needs a textbee version that has it.

## Troubleshooting

| Problem | What to do |
| --- | --- |
| "The API key is not valid" | Copy the key again from the textbee dashboard. Check that it is not revoked. |
| "This account has no devices" | Install the textbee app on the phone and sign in with the same account. |
| A send fails | The error shows the reason from textbee. Check that the phone is online and the textbee app has the SMS permission. |
| No event for received SMS | Turn on **Receive SMS** in the textbee app and in the integration options. Events can take up to the check interval to appear. |
| The integration asks for a new key | The key stopped working. Enter a new key from the same account. |

To report a problem, open an issue at [github.com/textbee/ha-textbee/issues](https://github.com/textbee/ha-textbee/issues) and attach the diagnostics file (**Settings** > **Devices & services** > **textbee** > menu > **Download diagnostics**). The diagnostics leave out the API key, phone numbers and message text.

## License

MIT. See [LICENSE](LICENSE).
