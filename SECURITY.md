# Security policy

## Reporting a vulnerability

Please report security problems privately through GitHub: on this repository, go to
**Security > Report a vulnerability**. Do not open a public issue for a security problem.

Expect a first reply within two weeks. Fixes go out as a new release.

## Scope

This integration talks to a Sungrow inverter on your local network and only reads from it.
The AES-128-ECB encryption it uses is dictated by the inverter's WiFi dongle; it is not a
design choice and cannot be strengthened from this side. Treat the inverter's Modbus port
as reachable by anything on the same network.

## Supported versions

Only the latest release is supported.
