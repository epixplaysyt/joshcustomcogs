# OrbitLink

OrbitLink keeps the event board up to date and lets line managers review Orbit inactivity notices in Discord DMs. The two features operate independently. You can use notices without publishing a board.

## Upgrade from EventBoard

Replace `[p]` with your bot prefix and `<repo>` with the name you gave this repository in Red. Back up Red's data. Unload the old extension before loading OrbitLink because they share settings and command names.

```text
[p]unload eventboard
[p]cog install <repo> orbitlink
[p]load orbitlink
```

OrbitLink uses the existing EventBoard configuration so the workspace URL, API key, board channel, message ID and colour survive the rename. Keep the old configuration data. The `eventset` alias remains available. Check any Red permission overrides or disabled-server settings associated with the old cog name.

## Connect Orbit

Run setup as the bot owner in the Discord server where the managers are members.

1. If the workspace isn't already configured, run `[p]orbitlink url https://YOUR_HOST/api/public/v1/workspace/GROUP_ID/notices`. Replace GROUP_ID with the numeric Roblox group ID. The existing `/sessions/upcoming` URL works too.
2. If needed, run `[p]orbitlink key` and paste the **workspace API key** into the private form. A board integration key can display events but cannot read or review notices. Never paste keys in chat.
3. In Orbit, set each employee's line manager and link the manager's Discord user ID on their workspace member profile. Confirm that the manager belongs to the Discord server and can receive bot DMs.
4. Run `[p]orbitlink notices on`. The first sync includes **all pending unexpired notices**. New notices are checked every minute. One server on the bot can handle a given workspace at a time.

Changing the workspace turns off notice reviews. Changing origin also clears the key. Confirm the new URL and key before enabling delivery again.

## Manager review

Staff submit notices in Orbit. OrbitLink looks up the staff member's line manager by Roblox ID, then looks up the manager's linked Discord ID. It never guesses by display name or posts a notice in a public channel.

The manager receives an embed with the staff username, Roblox ID, reason, and start and end times in their local timezone. Select **Approve** or **Deny**, optionally enter feedback, then submit the form. Closing the form leaves the notice pending. Comments go to Orbit and may be shown to the staff member.

OrbitLink rechecks the notice and assignment before sending the decision. Changed notices and new assignments get a fresh DM. Assignments for previously delivered notices refresh every five minutes or on manual sync. Old buttons cannot authorize a review. Previously delivered messages remain in Discord. When staff review through the website at the same instant as a Discord review, Orbit's API has no conditional update to guarantee which decision wins.

## Operations

| Bot owner command | Effect |
| --- | --- |
| `[p]orbitlink notices status` | Shows the last sync summary and the most recent delivery problem without notice text. |
| `[p]orbitlink notices sync` | Checks Orbit immediately and retries pending deliveries. |
| `[p]orbitlink notices off` | Pauses the poller and review actions for this server. Delivery records are retained for resuming. |
| `[p]orbitlink notices on` | Enables or resumes reviews. Existing pending buttons are restored after restart. |

If a DM is missing, check the line manager assignment, linked Discord ID, server membership and DM settings. Missing links and failed deliveries are retried. For HTTP 401 or 403, verify that the API key belongs to this workspace. A decision with an unclear result should be checked in Orbit before retrying.

Event board commands remain available under `[p]orbitlink channel`, `color`, `debug` and `refresh`. The event board refreshes every five minutes.
