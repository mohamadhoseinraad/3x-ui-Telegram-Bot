# Flask stylesheet

- `styles.css` is loaded directly by `templates/base.html`. Use the shared `:root` color variables and existing layout classes for related components.
- Check layout changes above and below the existing 720px breakpoint, with both English LTR and Persian RTL. Prefer logical CSS properties for directional spacing. Review the RTL rules at the bottom of the file when changing navigation, tables, or badges.
- Preserve horizontal scrolling in `.table-wrap` when working on wide admin and config tables. For form layout changes, check stacked mobile controls and keyboard focus.
