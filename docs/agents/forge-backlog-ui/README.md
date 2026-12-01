# Forge Backlog Manager UI preview shots

Synthetic Hub only (`ADHD_HUB_BACKLOG_ENABLED=true`, no forge provider). Captured by `scripts/browser_smoke.py`.

- `backlog-overview.png` — desktop empty overview / confirm path
- `backlog-mobile.png` — phone layout of the same screen

Regenerate:

```bash
ADHD_HUB_SCREENSHOT_DIR=/tmp/adhd-hub-backlog-preview \
  uv run --with playwright --extra dev python scripts/browser_smoke.py
cp /tmp/adhd-hub-backlog-preview/backlog-*.png docs/agents/forge-backlog-ui/
```
