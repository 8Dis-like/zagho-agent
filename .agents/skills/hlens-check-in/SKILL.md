---
name: hlens-check-in
description: Check the zagho-agent collector, aggregate exporter, and weekly HLens reflection. Use when the user asks what ran, how fresh the evidence is, what is scheduled next, or where to inspect a run.
---

# HLens check-in

Report the check time and all other times in Asia/Shanghai. Use the connected private GitHub repository `8Dis-like/zagho-agent` or a checkout with freshly fetched refs. This is a read-only status check.

1. Read `memory/COLLECTOR.md` on `main`, where the production exporter publishes. If `main` is readable and this file is absent, use the trial marker on `codex/cloud-lprm-evidence` and label it trial evidence. Report access errors, stale coverage, and incomplete scans on the selected branch. Give the branch and its latest all-tab scan time. The collector polls every 15 minutes and the exporter normally publishes this marker every six hours. For live worker status, use a matching process and fresh scan information only if connected to the host running that collector. Otherwise label live status unknown.
2. For the exporter, read the most recent commit that changed the marker on that branch. Report its publication time and link to the commit or marker. Compare scan coverage and publication time with the latest expected export slot at 00:00, 06:00, 12:00, or 18:00. The trial accepts scans up to 45 minutes old at publication. Account for an export in progress or a retry when describing a missed slot. If the branch or marker cannot be read, report the error and the last verifiable timestamp, if any.
3. For the weekly task, look up **Weekly HLens reflection** in Scheduled. Give its enabled state, next run, and latest recorded run and result if available. Include a run link when supplied. If Scheduled is inaccessible, report the planned Sunday 23:00 cadence as a plan and mark the run status unknown. Read `memory/HLENS.md` on `main` for the latest saved snapshot. A reflection may complete without changing that file.
4. Return a short row for each job with its last verified activity, next expected run, and any blocker. Link to the relevant evidence. Keep credentials, workbook routing, raw journal entries and the private ledger out of the report. To perform a reflection when explicitly requested, follow `memory/CLOUD_REFLECTION.md` on `main`.
