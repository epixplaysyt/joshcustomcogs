# Optional department roles for websites

Existing AppReader commands and CSV permissions stay the same. No listener starts unless the bot process has an APPREADER_SECRET. The optional service returns department names and ranks. It does not send applications, scores, contact details or the bot token.

## Select roles in Discord

Use your bot prefix in place of `!`. These commands require server administrator or Red admin permissions.

1. Use the existing `!setapprole "Game Design" @DesignReaders` command to set the reader role. Skip this step for departments that already have a reader role. Readers are **managers** on the website.
2. Run `!appranks "Game Design"`. Select the **Chairperson** and **Deputy manager** roles from the two Discord menus. Each selection saves immediately. Clear a selection to remove the mapping.
3. Repeat for other departments. The same role can chair multiple departments.

For a text command, use `!setapprank "Game Design" chairperson @DesignChairs` or `!setapprank "Game Design" deputy @DesignDeputies`. Omit the role to clear that mapping.

Each department returns the highest matching rank in this order, chairperson, manager, deputy. Discord admin privileges alone do not grant website access. Only give the chairperson role to people who should see confidential application details.

## Enable the local service

Set these environment variables on the RedBot process and restart it. Keep secrets outside source control and Discord messages.

- `APPREADER_SECRET` is an independent random secret shared with the website backend. Generate it with `python -c "import secrets; print(secrets.token_urlsafe(32))"`.
- `DISCORD_GUILD_ID` is the Discord server ID.
- `APPREADER_PORT` is optional and defaults to 7463.

The endpoint listens only on 127.0.0.1. Run the web backend on the same host or use a secure private tunnel. Do not expose the service directly to the internet. Unset APPREADER_SECRET and restart RedBot to disable it.

## Backend contract

After authenticating the user with Discord OAuth, the website backend sends a JSON POST to `http://127.0.0.1:7463/roles` with an `Authorization: Bearer <APPREADER_SECRET>` header. Derive the user ID from the authenticated Discord account. Keep the secret on the server.

```json
{"guild":"123456789012345678","user":"234567890123456789"}
```

Example response

```json
[{"department":"game design","rank":"manager"},{"department":"art","rank":"chairperson"}]
```

The third possible rank is `deputy`. Nonmembers and users without a mapped role receive an empty list. Deny staff access on errors or invalid responses. Use a short cache to limit Discord requests.

Run `python -m unittest discover -s tests -p test_appreader_webroles.py` in a RedBot environment to check the integration.
