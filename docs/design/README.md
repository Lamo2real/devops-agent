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
