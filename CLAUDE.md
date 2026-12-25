# ha-sungrow-sg

Home Assistant Marketplace integration (domain `sungrow_sg`) for Sungrow SG string
inverters over Sungrow's AES-encrypted Modbus TCP, with PVOutput upload. Planning notes and
decisions live in `~/code/homeassistant/docs/decisions.md`; the HA docs mirror (qmd) is in
`~/code/homeassistant/reference/`.

## Target hardware

Sungrow SG8KD (SG8K-D), single-phase, smart meter, no battery, Modbus unit 1; its address
is in the owner's notes (`~/code/homeassistant/docs/decisions.md`). Tools take the host as
an argument or `SUNGROW_HOST`. Plain Modbus reads return exception 4; the dongle needs the encrypted variant.
Read-only access only: never write registers on the real inverter.

## Rules

- Marketplace requirements: integration in `custom_components/sungrow_sg/`, `hacs.json`,
  manifest `version` matches the release tag, `issue_tracker` set, hassfest and
  `hacs/action` must pass, full GitHub releases.
- Protocol code (encryption, framing, register map) in its own module with no Home
  Assistant imports, so it can be tested alone and split into a library later.
- Follow the Integration Quality Scale rules as a guide (config flow, test before
  configure/setup, tests with full config-flow coverage).
- Translations go in `translations/en.json` (custom integrations do not use strings.json).
- Python via `uv` only.
- Licence: MIT. Written from scratch: no code copied from other projects. SunGather (GPL-3.0)
  and KRoperUK/sungrow-hass (MIT) may be consulted for facts only (register addresses,
  protocol behaviour, PVOutput parameters).
