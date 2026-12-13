Advanced moderation
===================

`ban` replaces `strictban`. Set `allow_appeals` to false for an unappealable ban; this requires Manager clearance. Normal ban approval levels still apply.

The duration field accepts free text:

| Input | Duration |
| --- | --- |
| `6 months`, `6mo` | Six calendar months |
| `14 days`, `14d` | Fourteen days |
| `12 hours`, `12h` | Twelve hours |
| `30 minutes`, `30m` | Thirty minutes |
| `1h30m` | One hour and thirty minutes |
| `permanent` | No automatic expiry |

`m` means minutes. `mo` means months. Calendar months and years are calculated from the time the ban is issued. A bare number retains the existing interpretation of days.

DM appeals
----------

Configure the review channel with `[p]advmodset appealschannel #appeals`. Users then receive an **Appeal punishment** button in DMs for appealable warnings, timeouts, kicks and bans. The button opens a form, and its answers are posted to the configured channel with **Accept appeal** and **Deny appeal** buttons. Only Managers and higher can accept or deny appeals.

- `[p]advmodset appealquestion <1–5> <question>` changes a question or appends the next question. Questions are limited to 45 characters; answers are limited to 1,000 characters each.
- `[p]advmodset appealdelay 0` enables immediate appeals. A custom duration sets a waiting period instead.
- `[p]advmodset rejoinchannel #welcome` configures the invitation source for accepted kick appeals.

Accepting removes the original warning, clears the original timeout or unbans the user. A kick cannot automatically put someone back into a Discord server, so an accepted kick appeal sends a single-use rejoin invitation valid for 24 hours. Denials notify the user without changing the punishment. A failed reversal leaves the appeal pending. Staff are told when a DM cannot be delivered.

Forms and reviews survive restarts. One appeal can be submitted per punishment. A superseded punishment or a ban/timeout changed by another moderation tool cannot be removed by an older appeal. Existing external appeal links remain available only for legacy punishment records; new cases use the DM forms.

After updating, reload the cog and enable/sync the updated commands through Red. This removes the old `strictban` application command. Existing punishments are not automatically converted into new appeal cases.

Evidence
--------

Discord images are uploaded directly to the moderation log or request message when available (up to 10 MiB). Signed Discord attachment links are supported. For images hosted elsewhere, upload the file to Discord to include it as an attachment. External URLs remain links, and Discord message/channel links show the channel and server. Durations use readable units such as `1 week` or `1 hour, 30 minutes`.

Class I and higher can use `[p]addevidence <case number or log message link/ID> <evidence link>` or `/addevidence` with an attachment. For prefix commands, upload the attachment with the command. Log links/IDs must refer to the configured AdvancedMod log channel in the current server. Staff must be able to view the destination log channel.

Additional evidence is posted as a reply to the original log with the submitting staff member's identity. For Red cases, the reason also gains the evidence and reply link. New AdvancedMod logs show their Red case number when case creation is enabled. Existing cases can use their Red log message; older AdvancedMod logs can be referenced by message link or ID. Original messages and attachments are preserved.


Log forwarding
--------------

From the source server, the bot owner can run `[p]advmodset forwardlogs <channel ID>` to copy new moderation action and additional evidence logs to a text channel in another server. Use `0` to disable forwarding. The bot must be in both servers and have View Channel, Send Messages, Embed Links and Attach Files in the destination. Use a private staff channel, as copies include evidence and case details.

The source server retains its regular logs, case numbers, approval requests and appeal controls. Forwarded copies include the source server and the evidence attachment when available.


New action logs in the source server include **Add evidence** and **Edit details** for Class I and higher. The evidence form accepts a Discord upload or a link and posts it as a reply to the original log. Edit details changes the displayed reason, records the latest editor and edit time, and updates the forwarded copy when available. The underlying punishment and its Red case reason stay as recorded. Long reasons use **Previous** and **Next**. The buttons work after reload, and the existing `addevidence` command also works on older logs.

Apply a punishment from a message
---------------------------------

Right-click a user's message and choose **Apps → Apply Punishment**. On mobile, long-press the message to open its menu. Choose Warn, Timeout, Kick, or Ban, enter a reason, and submit. Timeouts and bans offer duration presets and custom durations. The moderation log captures the selected message as text with its author, time, channel, and attachment names. Long captures include the full text in a text file. Moderators with Manage Messages can choose to delete the message after the action or approval request has logged its evidence. The bot also needs Manage Messages. Message-based bans preserve chat history. Warning history shows an archive link only when the moderator can read its moderation log channel.

The menu uses the same staff tiers, role hierarchy, approval requirements, and appeal settings as the moderation commands. Class I can warn, timeout, and request kicks. Ban requests require Class II, with Class III approval. Managers can disable ban appeals.

Enable the message command with `[p]slash enable "Apply Punishment" message`, then run `[p]slash sync`.


Replacing an active timeout or ban opens a confirmation with the original moderator, reason, and expiry when available. AdvancedMod uses its records and Discord audit logs to identify the original punishment. Ban overrides require View Audit Log and a matching ban entry so the confirmation applies to the same ban. The prefix commands send these prompts by DM. Slash commands, the message menu, and ban approvals show them privately in Discord. Automated warning escalation leaves active timeouts and bans in place.

If a warning was recorded for the same user in the last minute, the command shows the previous moderator and reason. Choose **Warn anyway** to confirm a separate warning. Prefix commands send the review privately by DM.
