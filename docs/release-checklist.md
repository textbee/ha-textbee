# Release checklist

Steps to publish the first release and list the integration in HACS. Checked in December 2026.

## 1. Brand images: current rule

- Since Home Assistant 2026.3, a custom integration ships its own brand images in `custom_components/<domain>/brand/`.
- Local images take precedence over images in the home-assistant/brands repository.
- The home-assistant/brands repository calls its `custom_integrations` folder legacy. No pull request there is needed.
- HACS checks for a `brand` folder with at least `icon.png`. It falls back to the brands repository only when the folder is missing.
- Icon size: 256 x 256 px for `icon.png` and 512 x 512 px for `icon@2x.png`. A square mark needs no separate logo. Home Assistant uses the icon instead.
- This repository has `brand/icon.png` and `brand/icon@2x.png`. Nothing else is needed.

Sources:

- https://developers.home-assistant.io/docs/core/integration/brand_images
- https://developers.home-assistant.io/docs/creating_integration_file_structure#brand-images---brand
- https://github.com/home-assistant/brands/blob/master/README.md
- https://contributors.home-assistant.io/blog/2026/02/24/brands-proxy-api/
- https://hacs.xyz/docs/publish/integration
- https://hacs.xyz/docs/publish/include

## 2. Publish steps, in order

1. Review the code and the README.
2. Make the repository public:
   ```
   gh repo edit textbee/ha-textbee --visibility public --accept-visibility-change-consequences
   ```
3. Run the Validate workflow again. The HACS job only runs on a public repository.
   ```
   gh workflow run validate.yml -R textbee/ha-textbee
   ```
4. Check that "HACS validation" and "hassfest" both pass. The HACS job must have no `ignore` key. Copy the two job URLs.
5. Create a full GitHub release, not only a tag:
   ```
   gh release create v1.0.0 -R textbee/ha-textbee --title "v1.0.0" --notes "First release."
   ```
6. Fork https://github.com/hacs/default from a personal account. HACS needs the pull request to be editable, so do not use an organization account.
7. In the fork, create a new branch from `master`.
8. Add `"textbee/ha-textbee"` to the `integration` file. Keep the list in alphabetical order.
9. Open the pull request with the text in section 3. Fill in the two run URLs from step 4.
10. Do not request reviews. The HACS team reviews in queue order, which can take months.

## 3. hacs/default pull request text

```
Add textbee/ha-textbee: send and receive SMS in Home Assistant through your own Android phone with textbee (open source SMS gateway).

## Checklist
- [x] I've read the [publishing documentation](https://hacs.xyz/docs/publish/start).
- [x] I've added the [HACS action](https://hacs.xyz/docs/publish/action) to my repository.
- [x] (For integrations only) I've added the [hassfest action](https://developers.home-assistant.io/blog/2020/04/16/hassfest/) to my repository.
- [x] The actions are passing without any disabled checks in my repository.
- [x] I've added a link to the action run on my repository below in the links section.
- [x] I've created a new release of the repository after the validation actions were run successfully.

## Links
Link to current release: <https://github.com/textbee/ha-textbee/releases/tag/v1.0.0>
Link to successful HACS action (without the `ignore` key): <HACS JOB URL FROM STEP 4>
Link to successful hassfest action (if integration): <HASSFEST JOB URL FROM STEP 4>
```

## 4. Open risks

- **Domain clash.** Another custom integration, onoffautomations/home-assistant-textbee, also uses the domain `textbee`. It is not in the HACS default list. Both cannot be installed at the same time. Its icons are in the legacy brands folder. Our local `brand` folder takes precedence on Home Assistant 2026.3 and newer.
- **Paging text in the API spec.** The spec for `GET /gateway/messages` says to resume from the last `nextCursor`. The server returns `nextCursor: null` on the last page. The integration does not use the cursor between polls, so it is not affected. The spec text should be corrected.
- **Very late SMS.** The API stores an SMS that reaches the server more than 24 hours late with its receive time. If the integration has already moved past that time, the SMS does not fire an event.
- **Late or unreadable messages.** A message that shows up more than 2 minutes after a newer one, or that has an unreadable time, does not fire an event.
- **Old self-hosted servers.** Receiving uses `GET /gateway/messages`. A self-hosted server without this endpoint cannot receive.
- **Plain HTTP.** A self-hosted base URL may use `http://` for local servers. The API key then travels without encryption on that network.
- **Test coverage of new releases.** The newest test package covers Home Assistant 2026.10.4. Releases 2026.11 and 2026.12 are only checked by hassfest, not by the test suite.
- **API load.** Each entry polls once per minute by default.
- **Real device test.** The pytest suite uses a mocked API. Run the live test in section 5 before the release.

## 5. Live test on a real Home Assistant

The Live test workflow replaces the manual test. It starts a throwaway Home Assistant container on the GitHub runner, with this integration mounted. Then `tests/live/live_check.py` drives Home Assistant through its REST and websocket APIs against the real textbee API and your phone. The workflow runs only when you start it.

A live run sends exactly one real SMS: from the phone to its own number. That one SMS tests both sending and receiving.

Files:

- Workflow: `.github/workflows/live-test.yml`. The Home Assistant version is `HA_IMAGE` at the top.
- Test driver: `tests/live/live_check.py`.

### 5.1 Set up once

1. On the phone, the textbee app is signed in and can send and receive SMS. The phone must be able to send an SMS to its own number. Most carriers allow this.
2. Add the repository secrets. Each command asks for the value:
   ```
   gh secret set TEXTBEE_API_KEY -R textbee/ha-textbee
   gh secret set TEXTBEE_TEST_NUMBER -R textbee/ha-textbee
   gh secret set TEXTBEE_DEVICE_ID -R textbee/ha-textbee
   ```
   - `TEXTBEE_API_KEY` (required): an API key of the account.
   - `TEXTBEE_TEST_NUMBER` (required): the phone's own number in international format, for example `+15555550123`.
   - `TEXTBEE_DEVICE_ID` (optional): the id of the phone in textbee. Set it only when the test phone is not the account's default sender. Without it, the test uses the device the setup form preselects, which is the default sender.

### 5.2 Run

```
gh workflow run live-test.yml -R textbee/ha-textbee
gh run list -R textbee/ha-textbee -w live-test.yml -L 1
gh run watch -R textbee/ha-textbee <run id>
```

A dry run needs no secrets and sends no SMS. It checks that Home Assistant starts, onboarding works, the integration loads, a wrong key shows the error, and the icon is served:

```
gh workflow run live-test.yml -R textbee/ha-textbee -f dry_run=true
```

Results:

- The job summary has one line per step.
- The artifact `live-test-<run id>` has the screenshots and `home-assistant.log`. The API key and the phone number are replaced in the log.
- The job fails when a required step shows FAIL or NOT RUN.

| Result | Meaning |
| --- | --- |
| PASS | The step works. |
| FAIL | A required step failed. The job fails. |
| WARN | An optional step failed (only the screenshots). The job does not fail. |
| SKIP | The step is not part of a dry run. |
| NOT RUN | An earlier step that it needs failed. |

### 5.3 Steps

| Step | Check | When it fails, look at |
| --- | --- | --- |
| 1 | The Home Assistant API answers within 5 minutes. | The image pull and the container log. |
| 2 | Onboarding creates a throwaway owner with a random password. Home Assistant reaches the running state. | A changed onboarding API in a new Home Assistant version. |
| 3 | `/api/brands/integration/textbee/icon.png?placeholder=no` returns exactly `brand/icon.png`. | A missing `brand` folder, or the icon of another integration with the domain `textbee`. |
| 4a | The config flow starts and shows the API key form. This proves the integration loads. | Import errors in the log. |
| 4b | A wrong key shows "The API key is not valid". | The API answered the wrong key with something other than HTTP 401, or the error mapping changed. |
| 4c | The real key shows the device step. The test picks the device and the entry loads. | The secrets. A clear message says when `TEXTBEE_DEVICE_ID` is not on the account. |
| 5 | The device and `sensor.<device>_last_received_sms` exist. The sensor is not unavailable. | The log for setup errors. |
| 6 | The options set the poll interval to 30 seconds, the minimum. The test listens to `textbee_sms_received`. | The options flow. |
| 7 | `textbee.send_sms` with a response returns an `sms_batch_id`. | The error text, the textbee dashboard and the phone. |
| 8 | An event with the exact test text fires within 5 minutes. The details show the text and the last 4 digits of the sender. | The phone is offline, the app does not upload received SMS, the carrier blocks SMS to the own number, or the account encrypts messages. |
| 9 | `recipients: [15555550123]`, a number and not text, fails with "Phone numbers must be text". Nothing is sent. | The recipient check in `services.py`. |
| 10 | Home Assistant restarts. After 2 more polls, no event with a message id from before the restart fires again. The test reads the events from the recorder database, so events during startup count too. | The poll position store in `coordinator.py`. |
| 11 | Default recipients in the options add the notify entity. The test sends nothing through it. | The options flow and `notify.py`. |
| 12 | The diagnostics have no API key, no phone number and no message text. | `TO_REDACT` in `diagnostics.py`. |
| 13 | Screenshots: integrations page with the textbee card and icon, config flow form, integration page and device page. Optional. | The screenshots in the artifact. Selectors can change with new frontend versions. |

Step 9 uses an entry id that does not exist. The recipient check runs before the entry lookup, so the expected error is the same. If the check ever breaks, the call fails on the unknown entry and still sends no second SMS.

Not covered by the live test: sending through the notify entity with a title, turning off Receive SMS, a revoked key and reauth, an SMS from another phone, and the install through HACS. For these, use the manual steps 1, 5, 7, 8 and 9 below.

### 5.4 Manual fallback

Use these steps when the workflow cannot run, or for the cases the live test does not cover.

1. In HACS, search for textbee, download it and restart Home Assistant. If HACS does not find textbee, or to test a build that is not released yet, add `https://github.com/textbee/ha-textbee` as a custom repository of type Integration and pick the version.
2. Add the textbee integration. First enter a wrong key. Expect "The API key is not valid". Then enter a real key and choose the phone. Check that the device and `sensor.<phone>_last_received_sms` exist. The sensor shows the time of the last SMS.
3. In Developer tools > Actions, run `textbee.send_sms`. Choose the phone, set `recipients: ["+<your number>"]` and a message, and turn on "Return response". Expect an `sms_batch_id`, the SMS on your phone and one batch in the textbee dashboard.
4. Run the action again with `recipients: [15555550123]`, without quotes. Expect the error "Phone numbers must be text". Nothing is sent.
5. In Developer tools > Events, listen to `textbee_sms_received`. Send an SMS to the phone from another phone. Expect one event within about 60 seconds. Older SMS must not fire. Note: a message that shows up in textbee more than 2 minutes after a newer one does not fire.
6. Restart Home Assistant. No old events fire. Send another SMS to the phone. Expect exactly one event.
7. In Configure, set Default recipients to your number. Run `notify.send_message` on `notify.<phone>` with a title. The SMS shows the title on the first line.
8. In Configure, turn off Receive SMS. The sensor goes away. Send an SMS to the phone. Turn Receive SMS on again. That SMS fires no event.
9. Revoke the API key in the textbee dashboard. Within a minute, Home Assistant asks for a new key. Enter a new key from the same account. The entry reloads.
10. Download the diagnostics. Check that the file has no API key, no phone numbers and no message text.
