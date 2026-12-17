# Previewing emails

`scripts/render_emails.py` renders every email NEXUS sends, as the recipient would see it, without sending anything. Use it to check a template or copy change, or to show sample emails to someone outside the team, such as AWS when requesting SES production access.

```bash
cd backend
uv run python -m scripts.render_emails
```

Open `tmp_emails/index.html` in a browser. It shows every email in its own frame, with the plain-text version underneath. Printing it to PDF puts one email on each page. The folder also holds each email's `.html` and `.txt` files, and it's gitignored.

Links use `FRONTEND_URL`, so they point at `localhost` by default. For samples that show the real domain, run `FRONTEND_URL=https://nexus.socalscioly.org uv run python -m scripts.render_emails`.

## How it works

- It calls the real builders in `app/services/email_service.py` and renders them with `render()`, so the output always matches the current templates, subjects, footers, and plain-text bodies.
- It never queues or sends anything, so no database or API key is needed.
- Tokens, recipients, and the tournament name are placeholders.
- A new email shows up only once it's listed in `_render_all()`, so add any new builder there.
