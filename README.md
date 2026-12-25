# Sungrow SG for Home Assistant

A Home Assistant integration for older Sungrow SG string inverters (starting with the
SG8K-D) whose WiFi dongle speaks Sungrow's encrypted Modbus TCP. Local polling, UI setup,
energy-dashboard sensors, and optional upload to PVOutput.

Status: early development. Works against an SG8K-D in testing; not yet released.

## Install

Through the Home Assistant Marketplace: **Settings > Marketplace > Add from link**, then
enter `rianbk/ha-sungrow-sg`.

## PVOutput

Optional. In **Settings > Devices & services > Sungrow SG > Configure**, turn on
**Upload to PVOutput** and enter your API key and system ID. Every 5 minutes, on the clock,
the integration uploads today's generation (v1) and consumption (v3) energy, generation (v2)
and consumption (v4) power, and grid voltage (v6). Nothing is uploaded while the inverter is
unreachable, for example overnight. The **PVOutput last upload** diagnostic sensor shows when
the last upload succeeded, with the last error as an attribute.
