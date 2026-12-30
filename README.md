# JMAP Mail for Home Assistant

A first-class Home Assistant integration for any [JMAP](https://jmap.io) server
(Stalwart, Fastmail, Cyrus, Apache James, …). JMAP's native push channel means
new-mail events arrive in HA within a second or two, with no IMAP IDLE polling and no
SMTP relay required.

## What you get

- **Push** via JMAP EventSource. Falls back to polling automatically.
- **Send mail** through HA's `notify` entity or the `jmap.send_email` service,
  including HTML, CC/BCC, custom headers, and attachments.
- **Sensors** for unread/total per mailbox, latest sender, latest subject. Names
  reflect the full mailbox path (e.g. `Inbox > Promotions > Travel unread`).
- **Binary sensors** for "has unread" per account and per mailbox.
- **Triggers** via the `jmap_new_email`, `jmap_email_deleted`, and
  `jmap_mailbox_changed` events.
- **Services** to mark read/unread, flag, archive, move, delete, search, and to
  read a mail's full body.
- **Multi-account** — add more than one entry, each is its own device.
- **Reverse-proxy friendly** — session URLs are re-anchored to the origin you
  actually connected to, so a server that advertises an internal `:8080` API
  URL still works when you reach it via `https://mail.example.com`.
- **Diagnostics** with credentials redacted.

## Install

### HACS (recommended)

1. HACS → Integrations → ⋮ → Custom repositories.
2. Add `https://github.com/bulwarkmail/homeassistant-jmap` as type *Integration*.
3. Install **JMAP Mail**, restart Home Assistant.
4. Settings → Devices & Services → *Add Integration* → **JMAP Mail**.

### Manual

Copy `custom_components/jmap` into your HA `config/custom_components/` directory
and restart.

## Configure

You'll need:

- **Server URL** — usually the base URL of your mail server. The integration
  will probe `/.well-known/jmap` if you give it a bare hostname. You can also
  paste the full session URL directly (e.g.
  `https://mail.example.com/.well-known/jmap`).
  Use `https://`: over `http://` your password or token travels unencrypted.
- **Bearer token** *or* **username + password**. Bearer tokens are preferred
  where supported; for Fastmail use an *app password*.

Once added, open **Configure** on the integration to:

- Change the poll interval and toggle push.
- Set a default From name and identity.
- Pick **additional mailboxes** to expose as devices/sensors. Only the inbox
  and the mailboxes you select here will get unread/total/has-unread entities;
  everything else stays out of the UI until you opt in.

## Use it

### Trigger an automation on new mail

```yaml
automation:
  - alias: "Ring doorbell email → porch lights on"
    trigger:
      - platform: event
        event_type: jmap_new_email
        event_data:
          # event_data fields: account, from, from_name, subject, preview,
          # mailbox_names, has_attachment, is_unread, ...
    condition:
      - condition: template
        value_template: >-
          {{ 'no-reply@ring.com' in trigger.event.data.from
             and 'motion' in trigger.event.data.subject | lower }}
    action:
      - service: light.turn_on
        target: { entity_id: light.porch }
        data: { brightness_pct: 100, color_temp: 250 }
      - service: notify.mobile_app_pixel
        data:
          message: "Ring: {{ trigger.event.data.subject }}"
```

### Read the body of a new mail

Events and sensors carry only the preview, up to 256 characters. For
the whole body, call `jmap.get_email` with the mail's id. It returns the fields
of the event plus `text`, `html` and `truncated`:

- `text`: the plain-text body. A mail that only has HTML gets that HTML turned
  into text.
- `html`: the HTML body, empty when the mail has none.
- `truncated`: true when a body was longer than 65,536 characters and was cut.

The body only goes into the service response, so it never lands in the
recorder database the way state attributes and events do.

Automations can call it and `jmap.search`. A person has to be an administrator
for either, also when the call comes from a script they start.

```yaml
automation:
  - alias: "Parcel tracking number from UPS mail"
    trigger:
      - platform: event
        event_type: jmap_new_email
    condition:
      - condition: template
        value_template: "{{ trigger.event.data.from | select('search', 'ups') | list | count > 0 }}"
    action:
      - service: jmap.get_email
        data:
          email_id: "{{ trigger.event.data.email_id }}"
        response_variable: mail
      - variables:
          tracking: "{{ mail.text | regex_findall('1Z[0-9A-Z]{16}') | first | default('') }}"
      - condition: template
        value_template: "{{ tracking != '' }}"
      - service: notify.mobile_app_pixel
        data:
          message: "UPS parcel {{ tracking }} is on its way"
```

With more than one account, pass `account` too, for example
`account: "{{ trigger.event.data.account }}"`.

### Send a notification *as* email

```yaml
script:
  email_household:
    sequence:
      - service: notify.send_message
        target:
          entity_id: notify.you_at_example_com_email
        data:
          message: "Water leak detected in the laundry."
          title: "🚨 Leak alert"
          data:
            to: ["alice@example.com", "bob@example.com"]
            html: "<h1>Leak alert</h1><p>Sensor: {{ states('sensor.laundry_leak') }}</p>"
```

Or the explicit service:

```yaml
service: jmap.send_email
data:
  to: ["family@example.com"]
  subject: "Solar production today"
  body: "Generated {{ states('sensor.solar_today') }} kWh"
  attachments:
    - /config/www/solar-chart.png
```

### Daily 8am digest

```yaml
automation:
  - alias: "Morning inbox briefing"
    trigger: { platform: time, at: "08:00:00" }
    action:
      - service: jmap.search
        data: { mailbox_role: inbox, unread_only: true, limit: 10 }
        response_variable: result
      - service: tts.cloud_say
        data:
          entity_id: media_player.kitchen
          message: >-
            You have {{ result.total }} unread emails.
            {% if result.emails %}Most recent from {{ result.emails[0].from_name or result.emails[0].from[0] }}:
            {{ result.emails[0].subject }}.{% endif %}
```

### Mark mail as read from a dashboard

Bind a button to the service:

```yaml
service: jmap.mark_read
data:
  email_id: "{{ state_attr('sensor.you_at_example_com_latest_sender', 'email_id') }}"
```

## Events

### `jmap_new_email`

```yaml
account: "you@example.com"
entry_id: "01HX..."
email_id: "M..."
thread_id: "T..."
mailbox_ids: ["mb-inbox-id"]
mailbox_names: ["Inbox"]
mailbox_roles: ["inbox"]
from: ["alice@example.com"]
from_name: "Alice"
to: ["you@example.com"]
subject: "Pull request review request"
preview: "Hi, could you take a look at..."
received_at: "2026-05-17T08:14:02Z"
has_attachment: false
is_unread: true
is_flagged: false
```

The event fires for new mail in every folder, Junk included. Check
`mailbox_roles` before an automation acts on a mail.

### `jmap_email_deleted`

```yaml
account: "you@example.com"
entry_id: "01HX..."
email_id: "M..."
```

### `jmap_mailbox_changed`

Fired whenever an unread or total count changes on a known mailbox. Useful for
"mailbox emptied" automations.

## Blueprints

Three drop-in blueprints ship in [`blueprints/`](./blueprints):

- `package_delivery_alert.yaml` — flash a light when a parcel-tracking email
  lands.
- `ring_email_lights.yaml` — turn lights on when a Ring motion email arrives.
- `daily_inbox_summary.yaml` — daily digest via TTS or mobile push.

## Permissions

Attachments must be in a folder Home Assistant allows: `config/www`, a media
folder, or a directory in `homeassistant.allowlist_external_dirs`. Links are
followed before the check. `secrets.yaml` and `.storage` are never attached,
and a file may be at most 25 MB. One refused file stops the whole message.

### Who sees what

Home Assistant has no per-user access to entities, so **every signed-in user**,
guests and wall tablets included, can see:

- the latest-mail sensors: sender, recipients, subject and the preview of up to
  256 characters, which often holds a sign-in code or a reset link. The recorder
  keeps them in its database like any other state;
- the unread and total counts and the folder names.

They can also call `jmap.send_email`, `mark_read`, `mark_unread`, `flag`,
`unflag`, `archive`, `move_to_mailbox` and `delete` (which removes a mail for
good). Only `jmap.search` and `jmap.get_email` need an administrator or an
automation. Use an account whose mail everyone in your home may see.

## Limitations

- The integration uses a single Email state token per account. After very long
  outages (state expiry), the next refresh resyncs from the latest inbox rather
  than reconstructing every missed message.
- JMAP push pings every 5 minutes by default; if you sit behind a proxy that
  closes idle connections, the integration auto-reconnects with backoff.
- Calendar/contacts (JSCalendar/JSContact) are out of scope for v1.

## License

MIT. See [LICENSE](./LICENSE).
