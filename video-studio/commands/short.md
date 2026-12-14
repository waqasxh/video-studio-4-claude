---
description: Make vertical B-roll clips for a YouTube Short / TikTok (drafts first, then finals)
argument-hint: <topic or shot description>
---

Use the `video-studio` skill. Topic: $ARGUMENTS

1. Propose **3 short B-roll shot prompts** (subject, action, camera, lighting, style), vertical 9:16, about 5 s each.
2. Call `estimate_cost` (provider `longcat`, resolution `480p`, then `720p`) for the 3 shots and show a small table: drafts total vs. finals total.
3. On the user's approval, render **drafts** with `longcat_generate quality=draft aspect_ratio=9:16` (add `confirm=true` only if the user approved a cost above the threshold). Report each file path.
4. Ask which drafts to keep, then on approval render **finals** with `quality=final` reusing the draft `seed`. Report paths and the actual cost.
5. After the finals, remind the user once about AI-content disclosure on YouTube and TikTok.
