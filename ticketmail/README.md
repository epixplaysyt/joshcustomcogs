Ticket assignments
==================

Ticket channels and command permissions belong to the staff server. Member role labels continue to come from the configured main server.

| Command | Action |
| --- | --- |
| `/modmail claim restrict:true` | Claim the ticket and restrict replies to its assigned staff. |
| `/modmail claim restrict:false` | Claim the ticket with ordinary staff replies enabled, or reopen replies on your existing claim. |
| `/modmail invite member:@staff` | The claimant sends a DM invitation to a staff-server member. |
| `/modmail unassign member:@staff` | The claimant removes a co-assignee or revokes an invitation. |
| `/modmail bypass` | An administrator explicitly joins a claimed ticket as a co-assignee. |

Replying and claiming require the ticket department role in the staff server or Administrator permission, plus View Channel and Send Messages for replies. Manage Messages alone and bot ownership alone do not grant reply access. Co-assignees must also have that department role or Administrator permission. This is checked both when inviting them and when they accept. Invitations last 24 hours and must be accepted. Acceptance grants access to the ticket channel; removing an invited co-assignee restores their previous permission overwrite. Assignment and invitation data survive restarts. Claimants cannot overwrite another person's claim.

Restricted replies apply to slash replies, prefix replies, snippets and outgoing reactions. Confirmation buttons recheck the assignment before sending. Internal staff notes remain available. Administrators must use the bypass command before replying to a restricted ticket; merely holding Administrator does not automatically join the assignment. Staff operations retain runtime permission checks, while replies, claims and invitations use department-role/Administrator checks. Removing the department role also removes reply access, even from an existing assignee.

Ticket blacklist
----------------

Run these commands in the configured staff server with **Manage Messages** or as the bot owner. Responses are private. Enter a Discord user ID or mention, including an ID for someone outside the staff server.

| Command | Action |
| --- | --- |
| /modmail blacklist add | Block a user indefinitely. An optional reason is visible only to authorized staff. |
| /modmail blacklist check | Look up a user and see who blocked them, when and why. |
| /modmail blacklist list | Show 20 blocked users at a time. Use the optional page number to see more. |
| /modmail blacklist remove | Restore ticket access and delete the stored blacklist entry. |

Blocks apply to the current staff server and survive restarts. Ticketmail silently ignores incoming messages, typing and new reactions from blocked users. They cannot open a ticket or be included in a new group ticket. Existing tickets stay open for staff replies and archival. Other participants can continue using group tickets. DMUtils sessions are independent.

Transcripts
-----------

Transcripts use a compact channel layout with message times, staff labels, embed cards and download cards. Original attachment bytes are included in the HTML. Supported image, audio and video attachments have previews; every attachment also has a download link. SVG and other file types are offered as downloads rather than rendered as active content.

The archive is self-contained and does not depend on signed Discord attachment URLs. Linked external images are listed as external links instead of broken previews. If the HTML exceeds Discord's upload limit, a ZIP containing the same HTML is attempted. If an attachment cannot be read, or the complete archive still exceeds the upload limit, the ticket is kept and the failure is reported in the channel.

Reload the cog and enable/sync the new application commands through Red after updating.


Message syncing
---------------

Use Discord’s **Reply** action on a forwarded message in the ticket channel to reply to the people linked to that message. Replies to internal notes stay in the staff channel. For newer messages, the bot uses Discord’s native reply reference where it has a matching message, with a short excerpt for context. Older messages remain available through the existing reply commands.

Deleting a DM marks its staff copy as deleted and keeps the original text and copied attachments for the transcript. Deleting the staff copy of an outgoing reply removes the bot’s delivered copies from recipients’ DMs. Reactions appear on the matching message as bot reactions. Removing the last matching reaction on one side removes the bot’s reaction on the other.

If a full transcript is too large, use `/modmail close text_only:True`. This keeps the conversation, reply context and attachment names, and skips file contents and profile pictures. The ticket closes after the archive is delivered. Reload Ticketmail and sync slash commands to see the new option.

Response times
--------------

Use `/modmail responsetimes` in the staff server to see each department's averages and sample counts. Set the optional `department` field to show one department. Department staff and administrators can use the command. The opening message shows the measured average for its department and support-hours category.

The clock starts at each participant's first unanswered DM and stops when Discord delivers a staff reply to that participant. Follow-up DMs do not restart the clock. Automated replies, internal notes and failed DM attempts do not count. The report groups samples by the time the DM arrived, using the support hours configured in UTC. A transfer keeps the user's original wait and credits the department assigned when staff replies.

Averages start fresh under this measurement. The earlier numbers remain in storage but are excluded because they included replies that may not have reached the user.
