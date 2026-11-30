# Privacy & Data Safety

This page is the store-facing summary of how Nexus Core handles user data.
It is the human-readable companion to the in-app notice shown before a message
is sent.

## Quick summary

- The app is local-first. Conversations, traces and audit logs stay on the
  device unless the user explicitly configures a remote model provider.
- When a provider is configured, the text the user submits (and the system /
  developer instructions built around it) is sent to that provider's
  `/chat/completions` endpoint for inference.
- Provider values are stored in a user-private config directory with `0700`
  permissions and `0600` files: `config.json` for the chosen endpoint/model and
  `provider-keys.json` for named API keys saved by the settings route. They are
  never written into the repository, an `.env` file in the working directory,
  logs, or error messages.
- Remote endpoints must use HTTPS. Plain HTTP is accepted only for loopback
  providers on the same device (`localhost`, `127.0.0.*`, `::1`); private LAN
  addresses are rejected by both the API backend and the setup tool.
- The API key is optional. It is empty for keyless local providers and is
  requested with a hidden prompt for remote providers.
- A URL token is never accepted by the web UI and is never persisted. Browser
  token state, when used, must be set through trusted local browser storage.

## Data Safety map

| Data type | Collected / stored | Purpose | Shared with | Storage | User controls |
| --- | --- | --- | --- | --- | --- |
| User prompts and code snippets | Only when a user submits them | Generate a model answer | Selected model provider (remote or local) | Local conversation/trace files; no server-side account by default | Edit or delete local traces; choose local provider; avoid sensitive input |
| System / developer instructions | Generated per request | Route to an agent and apply safety rules | Same selected provider | Not persisted by the provider settings store | Choose agent; review in-app notice before sending |
| Model answers | Returned to the UI and shown to the user | Display and optional audit | Not sent onward by the core | Local trace files | Delete local traces |
| Provider endpoint URL | Only when configured | Locate the model API | Not shared by the app | Private `config.json` (`0600`) | `--check`, `--verify`, `--clear`, or re-run setup |
| Provider model name | Only when configured | Select the model | Sent in each inference request | Private `config.json` (`0600`) | Re-run setup |
| Provider API key | Only when configured | Authenticate to the user's provider | Only the configured endpoint | Private `config.json` or `provider-keys.json` (`0600`), hidden prompt | `--clear` deletes both stores; `MIND_PROVIDER` selects a named key; never printed |
| Access token for local UI | Optional, local only | Attach `X-Auth-Token` to mutating UI requests | Not sent to model providers | Browser local storage; never read from URL | Clear browser storage; server operator sets token |
| Telemetry / audit events | Local file by default | Reproducibility and governance | Not sent to model providers | Local audit/trace files | Delete local audit files where permitted |

## What is not collected

- No advertising identifier, contact list, camera roll, precise location,
  microphone recording, or contacts are collected by the core.
- No analytics SDK, crash-reporting SDK, font CDN, or remote asset loader is
  bundled in the ZUI.
- No provider secret is included in logs, exception messages, or the URL bar.

## Network behavior

- Default operation is offline/hermetic with the deterministic mock provider.
- A remote provider is used only after explicit setup or explicit environment
  configuration.
- `http://` is rejected for every non-loopback host by both the API backend and
  the setup tool; `https://` is required for remote inference.
- Redirects are revalidated against the same URL policy, and `Authorization` is
  stripped when a redirect changes host or scheme.
- Provider verification makes one tiny OpenAI-compatible request (`ping`) and
  does not save a configuration when that request fails.

## Reporting harmful output

Use the **In-app Report** link in the ZUI (or the private reporting channel in
[`SECURITY.md`](../SECURITY.md)) to report harmful, unsafe, or unexpectedly
leaking output. Include the affected version, a minimal reproducer, and what
you observed. Do not paste API keys or private data into a report.

## Retention and deletion

- Local traces, conversations, and audit logs remain on the device until the
  user deletes them.
- Both provider config files can be removed with
  `python3 tools/provider_settings.py --clear`.
- Deleting the app data directory removes local traces and provider settings;
  it does not delete data already sent to a configured third-party provider.

## Children and sensitive data

The app is a developer tool, not directed at children. Do not submit personal,
confidential, or regulated data to a third-party model provider unless that
provider is approved by your organization and covered by its own terms.
