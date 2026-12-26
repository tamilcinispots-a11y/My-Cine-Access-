# Additional requirements — admin dashboard, backup, restore, broadcast

## Count tracking start point
Counts begin from the moment the bot is first started with these features enabled.
- Do not attempt to invent historical join/leave totals for members who joined or left before tracking began.
- Count each observed join and leave event once, using Telegram update identifiers / membership transition checks to prevent duplicate increments.
- Track Direct File Channel and Official Channel independently.
- The bot must be an administrator in both channels and receive `chat_member` updates.
- Persist counts in the database so a restart does not reset them.

## Admin live count message
Maintain one count message in the admin chat:
```
Join Direct Channel Count : 01
Left Direct Channel Count: 00

Join Official Channel Count : 01
Left Official Channel Count: 00
```
When a count changes, edit the existing message. If editing is impossible, delete the old one and send a replacement. Keep only one current count message.

## Help-message editor
Admin-only commands / menu to edit each step independently:
- Tamil text for referral
- English text for referral
- Tamil text for Official Channel
- English text for Official Channel
- Tamil text for Direct File Channel
- English text for Direct File Channel
- Tamil text for waiting approval / status / expiry
- English equivalents
Save all text in persistent database settings. Users receive only the current step's help text.

## Backup / restore
- Every 15 minutes create a consistent database backup and send it to the configured backup channel.
- Persist the backup channel message ID and timestamp.
- On startup, if the local database is missing or invalid, restore the latest verified backup from the backup channel before accepting users.
- Do not overwrite a valid, newer local database with an older channel backup.
- After successful restore, resume scheduled backups.
- Configure `BACKUP_CHANNEL_ID` in Render environment variables and make the bot an admin in that channel with permission to post and retrieve messages/files.
- For stronger durability, use SQLite WAL mode, atomic backup files, integrity checks, and a startup lock.
- Important: a backup channel is not a substitute for durable storage if Telegram file retrieval fails. Keep an additional off-platform backup if possible.

## Broadcast
- Admin-only `/broadcast` flow.
- Send the prepared text/media to all users who have started the bot and are stored in the database.
- Rate-limit sends, handle blocked bots and Telegram flood-wait responses, and report sent/failed counts to the admin.
- Never allow regular users to invoke broadcast.

## Render deployment
Set environment variables in Render, not in source code:
`BOT_TOKEN`, `ADMIN_ID`, `OFFICIAL_CHANNEL_ID`, `FILE_CHANNEL_ID`, `BACKUP_CHANNEL_ID`, `DATABASE_PATH`.
Do not commit secrets to GitHub.


## Clarification: separate joined-member totals
The admin count display must show the current number of joined members for each channel separately (not a combined total and not a requirement that the same user must join both channels):
- Direct File Channel joined members: count users whose current membership status is member/administrator/creator.
- Official Channel joined members: count users whose current membership status is member/administrator/creator.
- Pending join requests are excluded.
- Also show cumulative Join and Left event totals separately if requested in the dashboard.
- On a user's first `/start`, do not add them to either channel's joined-member count. Add them only after Telegram confirms their membership in that channel.
- Keep the admin's live count message updated by editing the same message; do not send a new message for every count change.


## Final admin count message format
Maintain exactly one editable admin count message with this layout:
```
📊 CHANNEL MEMBERS COUNT
Bot Start By User Count : 00

Direct File Channel
Joined Members : 01
Left Members   : 00

Official Channel
Joined Members : 01
Left Members   : 00
```
- `Bot Start By User Count` is the total number of distinct Telegram users who have started the bot at least once. Count each Telegram user once only; repeated `/start` commands do not increase it.
- Direct File Channel and Official Channel joined counts are current member totals for each channel independently, excluding pending join requests.
- Left Members are cumulative observed leave/removal events since tracking began. Deduplicate membership updates.
- Update the existing admin message when any value changes; do not send a new message each time.
