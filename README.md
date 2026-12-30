These cogs are made specifically for my own bots.

## Upgrading the cogs

Back up Red's data before upgrading. Replace `[p]` with the bot's prefix. Run credential setup in a DM with the bot and keep application uploads in a private staff channel.

| Cog | What to check |
| --- | --- |
| AdvancedMod | Review past automated bans against the thresholds that were in effect. Older versions could turn temporary escalations into permanent bans. This upgrade does not change those bans. For old timers without a matching case ID, check the moderation channel and confirm the current Discord ban manually. Verified temporary bans still expire while the cog is disabled. |
| Ticketmail | Ensure the staff destination is set. Running `[p]modmailset setdefault` in a different server **moves open tickets**. Local managers retain this authority. Choose private department roles. Transfer or close open tickets before changing a department's role. Transfers and escalations replace ticket overwrites and release claims. |
| DMUtils | Staff sessions last up to 24 hours and end on restart. When a ticket and a staff session are open together, reply directly to the relevant message. Plain `stop` ends an active staff session. Without one, Ticketmail handles the message normally. |
| Autorole and Last to Leave | Re-save `[p]roleauto trigger`, `[p]roleauto replacement` and `[p]ltl setup` with a manager who can manage the selected roles. Give event participants a dedicated low-privilege role. Check pre-upgrade event roles manually because their original ownership is unknown. |
| [OrbitLink](orbitlink/README.md) | Formerly EventBoard. Unload the old cog and install and load `orbitlink`. Existing board settings carry over. The bot owner approves the HTTPS endpoint with `[p]orbitlink url <url>`. Run `[p]orbitlink key` in that server, click **Enter API key**, and paste only the Orbit API key into the private form. Never put the key in a chat message. Existing keys keep working for the approved origin. Changing the origin clears the key. Grant Read Message History to update the existing board. |
| Roblox audit | Each `[p]rblxaudit setup` starts a fresh sync of the latest 100 entries to limit historical alerts. Subsequent polls read all new entries across pages. To set or rotate a key, the bot owner uses `[p]set api roblox_<guild_id> api_key <key>` in DM and `[p]rblxaudit setkey` in the server. Roblox audit removes the temporary shared key after import. |
| PrizeLogger | Use `[p]clickupset key <key>` in DM. Configure `[p]clickupset discordfield <field_id>` with a trusted ClickUp **text** field containing exact Discord IDs for externally created tasks. Tasks without a stored recipient or this field skip delivery. |
| AppReader | Keep a secure source copy of the CSV. Loading the cog removes old raw CSV copies from Red Config. Parsed applications and votes remain. Supply one `Discord Username` column and a staff-verified `Discord ID` column for delivery. Use `[p]replaceapps <department>` with the full batch to link older entries. Check recipient IDs in the DM preview before confirming. All current human readers must vote for automatic acceptance. |
| Wordle | Set answers via `/setwordle` and configure the results channel with `/setwordlechannel`. If the channel is unavailable, Wordle retries every 30 minutes for seven UTC days, then logs the expiry and removes the unpublished results. Reopen with `/wordle` for server-specific buttons. An old same-day game carries over only when its server can be determined unambiguously. |
| QuotaTracker | The main tracking server, cross-server queries and shared navigation are intentional. Restrict command access to trusted staff. The rollover fix prevents new duplicate entries and leaves old history intact. |
| ServerGuard and Components | Attach images directly for `[p]serverguard addhash`. JSON uploads are capped at 64 KiB. Use link buttons for messages posted through Components. |
| DynaBoard | Republish existing boards once to register their message IDs for automatic menu refresh. |

Red's bundled Mod and Warnings overlap AdvancedMod commands including `ban`, `kick`, `warn`, `warnings` and `unwarn`. Audio overlaps DMUtils commands `stop` and `search`. Avoid loading overlapping command providers together.

## OrbitLink notices

With a workspace API key configured, the bot owner can run `[p]orbitlink notices on` to start sending pending inactivity notices to line managers in Discord DMs. See the [setup and review guide](orbitlink/README.md) for requirements and troubleshooting. Existing `[p]eventset` commands still work.

## Orbit connection checks

Use the HTTPS endpoint on your Orbit instance ending in `/api/public/v1/workspace/<numeric_group_id>/sessions/upcoming`. Both key types use the same private `[p]orbitlink key` form. Paste only the key.

- Workspace API keys starting with `orbit_` use bearer authentication and keep the configured query parameters.
- The 32-character hexadecimal key supplied by Orbit's board integration uses the raw Authorization header on this route. Orbit only permits the category filter for board requests. OrbitLink drops other query parameters, including pagination, when using a board key.

Run `[p]orbitlink debug` to check the connection without updating Discord. HTTP 401 or 403 means you should verify the key belongs to that workspace. A successful response with zero events means the API responded but the returned sessions contained no event categories. Orbit's default upcoming window is 24 hours. Run `[p]orbitlink refresh` to update the board.

## Data and recovery

Each cog's `info.json` describes its stored data. Use Red's deletion process for linked applications, votes, quota records, DMUtils receipts, game data and reporter identifiers. Legacy applications without IDs need manual review. Active ticket routing and event ownership remain available for cleanup. Moderation records, evidence, appeals and payout records remain for staff review and reconciliation. Set retention separately for Discord messages, uploaded CSVs, ClickUp and backups.

Ticketmail imports only DMs linked to the current ticket. Ask users to resubmit older unlinked material. A failed archive leaves the ticket open. Text-only close omits attachments. ModmailerViewer caches archives for up to 28 days and reconciles deletions after a successful Discord history scan.

See [the test instructions](tests/README.md) for the offline regression suite.
