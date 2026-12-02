# Changelog

## Unreleased

- Network tab: growth of rx/tx_dropped no longer turns a port yellow; Linux
  counts harmless LLDP and unknown-protocol frames there, so drops are shown
  as muted info and only errors raise the warning.
- Network history: a missing error/drop counter is stored as empty instead
  of 0, which caused fake "drops growing: 2934" jumps.
- Collector: guest checks now use the command exit code; a CT whose `pct exec`
  fails is marked unresponsive, and a VM whose guest agent times out counts as
  not answering ("agent not running" stays unknown, not hung).
- Collector: flag thresholds match the 2-minute collector timer (loop/vm-spin
  30 min, vm-hung 10 min, unhealthy 5 min were twice as long before).
- Ingest: a host with no IP address or no temperature sensor is no longer
  rejected with HTTP 400.

## 1.4.0 — 2026-12-02

- Hosts → Network tab: per-port link, speed, MTU, error and drop counters,
  link flaps, and bridges with IPv4; rows are coloured red, yellow or grey.
- Larger tree toggle arrows.

## 1.3 — 2026-12-01

- Security hardening (17 audit findings).
- Backup failures are cleared after a later successful run.

## Earlier

- Initial versions: hosts and NAS monitoring web UI, installer, agent.
