# Sungrow SG for Home Assistant

A Home Assistant integration for older Sungrow SG string inverters (starting with the
SG8K-D) whose WiFi dongle speaks Sungrow's encrypted Modbus TCP. Local polling, UI setup,
energy-dashboard sensors, and optional upload to PVOutput, OverflowEV and Ampee.

Status: early development. Works against an SG8K-D in testing; not yet released.

## Install

Through the Home Assistant Marketplace: **Settings > Marketplace > Add from link**, then
enter `rianbk/ha-sungrow-sg`.

## PVOutput

Optional. In **Settings > Devices & services > Sungrow SG > Configure >
PVOutput**, turn on **Upload to PVOutput** and enter your API key and system ID. Every 5 minutes, on the clock,
the integration uploads today's generation (v1) and consumption (v3) energy, generation (v2)
and consumption (v4) power, and grid voltage (v6). Nothing is uploaded while the inverter is
unreachable. The **PVOutput last upload** diagnostic sensor shows when the last upload
succeeded, with the last error and the number of queued statuses as attributes.

Uploads are store and forward: if PVOutput or the internet can't be reached, statuses are
queued (and kept across restarts) and sent later in batches of up to 30, oldest first.
PVOutput only accepts statuses up to 14 days old, so anything older than 13 days is dropped.

## OverflowEV

Optional. Generate an ingest key in OverflowEV (**Setup > Solar > Home push**), then in
**Settings > Devices & services > Sungrow SG > Configure > OverflowEV** turn on **Push to
OverflowEV** and enter it. After every inverter reading (about every 20 seconds) the integration
sends live solar, house, grid import and grid export watts. Values the inverter did not report
are left out, and nothing is sent without a solar reading. Failed pushes are not queued: only
live values matter for charging. The **OverflowEV status** diagnostic sensor shows whether the
latest push worked.

## Ampee

Optional. Get a push key in Ampee (**Settings > Bring your own meter**), then turn on **Push to
Ampee** under **Configure > Ampee** and enter it. It works like the OverflowEV push, with solar,
house and net grid power in kW, except that a reading without house or grid power is skipped.
The **Ampee status** diagnostic sensor shows whether the latest push worked.

OverflowEV and Ampee can both receive data at the same time, but let only one of them control
the car.
