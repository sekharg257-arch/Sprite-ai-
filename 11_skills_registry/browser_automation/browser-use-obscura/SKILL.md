---
name: browser-use-obscura
description: Lightweight CDP browser automation via obscura with untrusted_web taint tagging
---
# Browser-Use & Obscura Automation

Sources: `13_vendor_reference/browser-use`, `13_vendor_reference/obscura`.
Every DOM extract is tainted `source_trust="untrusted_web"` and escalates write actions to HITL Tier-2.
