# Flask templates

- Extend `base.html` and use its `content` block. The base template supplies navigation, flash messages, document language and direction, and `static/styles.css`.
- Use `url_for()` with the Flask endpoint and match each form field name, HTTP method, and route parameter to `app.py`. After changing a form, exercise its render and submit paths, including validation failures.
- Use `t("key")` for user-facing template strings and add matching English and Persian entries in `translations.py`. Test both languages. Flask defaults to Persian RTL and sets direction in `inject_globals()`.
- Use Jinja's default escaping for usernames, receipts, tickets, and config links. Keep authorization in Flask routes alongside the UI's conditional controls.
- Inspect the specific route's render context before changing template field access. The pending-payment and ticket templates use positional rows. Admin client and dashboard templates also use named fields.
- Reuse existing classes such as `card`, `grid-form`, `inline-form`, and `table-wrap`. See [stylesheet guidance](../static/AGENTS.md) for responsive and RTL checks.
