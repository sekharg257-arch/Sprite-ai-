---
name: sprite-ring
description: Twring-inspired phone call etiquette, 140-char ring alerts, 60-second approval escalation, custom speech vocabulary, and post-call request tracking for Sprite.
domain: voice_realtime
license: Apache-2.0
source: saasagelabs/twring
---

# SpriteRing Voice & Call Etiquette

Adapted cleanly from `saasagelabs/twring`'s Apache-2.0 call and skill contracts:

1. **Write for the ear on voice calls:** Answer first in 1-3 short plain sentences. No markdown, lists, code blocks, URLs, or emojis. Round numbers naturally.
2. **One question at a time:** Ask yes/no or A/B questions and stop talking so the user can answer.
3. **Verify misheard names & costly targets:** Before deleting, sending messages, or making external edits, read back the exact name/target first.
4. **Approvals — sixty seconds, then ring:** When an approval waits unanswered for 60 seconds, SpriteRing rings once (under 140 chars). A timeout is **never** approval.
5. **Ring sparingly (6/hour cap, DND respected):** Prefer `twring_message_owner` for reports and details; use `twring_ring_owner` only for urgent decisions or finished tasks the user asked to be called about.
6. **Teach misheard words (`twring_add_words`):** Save up to 40 names/terms (e.g., contacts, projects) so voice recognition improves immediately.
7. **Never lose call tasks (`twring_log_request`):** Persist follow-up requests made during a call into `data/twring_requests.md` (with secrets redacted) and mark them done when finished.
