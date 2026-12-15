# Design drawings

| File | What |
| --- | --- |
| [room-dimensions.html](room-dimensions.html) | Dimensional drawing of the crew room layout (UI-ROOM-001): every spacing, size and offset as a code, with its variable in `styles.css` |
| [room-dimensions-motion.html](room-dimensions-motion.html) | The same sheet as a ~10 s film; `?t=4.5` freezes a frame |
| [room-dimensions-motion.mp4](room-dimensions-motion.mp4) | Rendered film, 1920×1080, 30 fps |

The layout tokens at the top of `src/devops_agent_lambdas/crew/web/styles.css` (`--s1`, `--s2`, `--s3`,
`--control-h`, `--card-h`, `--avatar`, `--hud-h`) are the codes on the sheet. Change a token and the
drawing's table together.

After changing the drawing, rebuild the film and the video:

```bash
python3 docs/design/build_motion.py
```

```bash
docs/design/render_motion.sh
```

The drawings open from disk in any browser; the film needs JavaScript.

## Crew room design system

Everything lives at the top of `styles.css`; components below it use only these tokens.

| Group | Tokens | Rule |
| --- | --- | --- |
| Type | `--t-xs` 12, `--t-sm` 13, `--t-md` 15, `--t-lg` 17, `--t-xl` 20, `--t-2xl` 24, `--t-3xl` 32 | Inter for anything read for more than a glance; Silkscreen (pixel) for names, headings, buttons and tags, never below 12px |
| Space | `--sp-1` to `--sp-7` (4, 8, 12, 16, 24, 32, 48) | A 4px grid; the drawing's `--s1`, `--s2`, `--s3` stay as the layout edges |
| Colour | `--night*` surfaces, `--stone*` lines, `--bone` / `--dim` / `--cloud` text, `--agent*` accent, `--go`, `--warn*`, `--bad*` | Text is at least 4.5:1 on every surface (quietest is `--cloud`, 5.7:1 on `--night-2`) |
| Motion | `steps()` for sprites and pixel effects, `--ease-out` for layout | Everything stops under `prefers-reduced-motion`; sound is off until the operator turns it on |

States every control has: rest, hover, `:focus-visible` (3px orange outline), active (presses 4px), disabled (50%, no pointer),
loading (`.loading`: label kept, pixel bar marches, no layout shift) and error (`aria-invalid`, `.banner.bad`, `.error-text`).
Empty and failed screens use one component (`stateCard` in `app.js`: faded agent, title, one sentence, one action).
Touch devices (`pointer: coarse`) get 44px targets. Fonts are served by the Lambda from `web/fonts/` (see its README).
