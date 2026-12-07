# Design notes

Notes for maintainers. They record the rules the integration follows and why it is built the way it is. Checked in December 2026.

## Platform rules that shape the code

| Rule | Source | What we do |
| --- | --- | --- |
| HACS needs one integration in `custom_components/<domain>/`, a `hacs.json` with `name`, a manifest with `domain`, `documentation`, `issue_tracker`, `codeowners`, `name` and `version`, a description, topics and a README. | hacs.xyz/docs/publish/start and /integration | All present. |
| HACS needs brand images. Since Home Assistant 2026.3 a custom integration ships them in `custom_components/<domain>/brand/`. The home-assistant/brands repository now calls its custom integrations folder legacy. | developers.home-assistant.io/docs/core/integration/brand_images | `brand/icon.png` (256 px) and `brand/icon@2x.png` (512 px). No separate logo: the mark is square, and Home Assistant uses the icon as the logo. |
| HACS default inclusion needs a public repository, a full GitHub release, and the HACS action and hassfest passing with no ignored checks. | hacs.xyz/docs/publish/include | CI runs both on every push and daily. |
| Actions are registered in `async_setup`, not per entry. They raise `ServiceValidationError` for bad input and check that the entry is loaded. | Quality scale rule `action-setup` | `services.py`. |
| An action that needs a config entry takes `config_entry_id` as its target, not a device or entity. | developers.home-assistant.io/docs/dev_101_services | `textbee.send_sms` takes `config_entry_id`. |
| Strings in translations must not contain URLs. Use description placeholders. | hassfest translations check | The dashboard URL and the default base URL are placeholders. |
| The user profile "advanced mode" is deprecated. Extra fields go in a form section. | Developer blog, 2026-05-26 | The base URL is in a collapsed "Advanced options" section. |
| An update listener together with a reloading config flow is an error from 2026.12. | Developer blog, 2026-05-07 | No update listener. The options flow uses `OptionsFlowWithReload`. |
| Home Assistant 2026.9 replaced voluptuous with probatio. `import voluptuous` still works through an alias. | Developer blog, 2026-09-30 | We import `voluptuous` so the same code runs on 2026.3 and on current releases. |

## Choices

| Choice | Reason |
| --- | --- |
| `integration_type: device` | Each config entry is one Android phone and creates one device. |
| `iot_class: cloud_polling` | The integration calls the textbee cloud API and polls for received SMS. |
| No external requirements | The API needs three calls. A small client on the shared aiohttp session avoids a blocking SDK and a dependency to keep in step. |
| Send through `POST /gateway/send-sms` with `deviceId` in the body | This is the current send endpoint in the API spec. |
| One `Idempotency-Key` (uuid4) per action call, no retries | A send costs the user real messages. If a request times out, the caller decides, and the error says the SMS may have been sent. The key lets the server drop a duplicate of the same request. |
| Recipients must be strings | YAML and Home Assistant templates turn `+15555550123` into an integer and drop the plus. Sending to that integer can reach a different number, so the action refuses it and the error explains the list form for templates. |
| `sim_slot` is 1 based (1 is SIM 1) | Phones and users count SIMs from 1. The client converts it to the 0 based `simSlotIndex`. Event data uses the same numbering. |
| Notify entity only when default recipients are set | `notify.send_message` has no recipient field, so the entity is only useful with fixed numbers. Without them there is no entity, instead of an entity that always fails. |
| Received SMS by polling `GET /gateway/messages` | Home Assistant often has no public URL, so a webhook from textbee cannot reach it. Polling works everywhere. |
| Poll filter: `direction=received`, `deviceIds=<device>`, `order=asc`, `from=<newest seen createdAt minus 2 minutes>`, follow `nextCursor` while `hasMore` | Asks only for recent messages. `nextCursor` is null on the last page, so the integration keeps its own position instead of a cursor. |
| Dedupe: store the `createdAt` of the newest seen message and the ids of all messages seen in the 2 minutes before it | The 2 minute window finds a message that becomes visible after a newer one (two uploads at the same moment, or two API servers with slightly different clocks). The ids stop it from firing twice. Messages stored in the same millisecond are not lost. |
| Baseline at first start: read the newest received messages and mark the ones in the 2 minute window as seen | Messages from before setup never fire. Using server times avoids clock skew between Home Assistant and textbee. |
| Save the position before the events fire | After a crash between the two, a message is missed instead of fired twice. An automation that replies by SMS should never reply twice. |
| Known gap | The API stores a received message that reaches the server more than 24 hours late with `createdAt` set to its receive time. If the integration has already moved past that time, the message never fires. |
| Position kept in `.storage/textbee.<entry_id>` | A restart does not fire old messages again. SMS that arrive while Home Assistant is down fire after it starts. |
| Turning Receive SMS off deletes the position | Turning it on again starts from a new baseline, so a backlog never floods automations. |
| Sensor state is the receive time | A timestamp changes for every new SMS, also from the same sender. The text stays out of the recorder. |
| Diagnostics redact the key, recipients, sender, text, account id, ICCID and build fingerprint | Diagnostics files get attached to public issues. |
