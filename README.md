# Telegram Referral Access Bot

A starter repository for a Telegram referral workflow with:
- One configured Admin ID as the only manager.
- User-facing Tamil + English step-by-step help.
- One genuine new-user referral required for each access period.
- Official Channel approval handled by a separate approval bot.
- Membership verification before revealing the Direct File Channel link.
- Manual approval for Direct File Channel join requests.
- 30-day validity from the Direct File Channel join-request time, a 3-day grace period, and removal/unban on day 33.
- Per-user invite links revoked after 5 minutes.
- `/start` for existing users displays their current status and remaining days; it does not restart or reset their process.

## Important setup

1. Create a Telegram bot with BotFather.
2. Add this bot as an administrator in BOTH channels:
   - Official Channel: permission to invite users / manage invite links and read member status.
   - Direct File Channel: permission to invite users, manage join requests, ban/restrict members, and unban members.
3. Your separate Official Channel approval bot continues approving Official Channel join requests. This bot only checks whether the user is already a member.
4. Set the bot token, the single Admin Telegram user ID, and both channel IDs in `.env`.
5. The Admin sets the two invite-link templates/links using the admin-only commands below. Users cannot change channel links.
6. Run with Python 3.11+.

## Install and run

```bash
python -m venv .venv
source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env
# Edit .env
python -m bot.main
```

## Environment

- `BOT_TOKEN`: secret bot token. Never share it in chat or commit it.
- `ADMIN_ID`: the one Telegram user ID allowed to manage the bot.
- `OFFICIAL_CHANNEL_ID`: numeric channel ID, e.g. `-100...`.
- `FILE_CHANNEL_ID`: numeric channel ID, e.g. `-100...`.
- `DATABASE_PATH`: SQLite database path.
- `TIMEZONE`: defaults to `Asia/Kolkata`.

## Admin-only commands

Only the exact `ADMIN_ID` can use these:
- `/set_official_link https://t.me/+...`
- `/set_file_link https://t.me/+...`
- `/status` — overview of referral/access records.

The user-facing bot never displays permanent channel links. For production, replace the admin-set invite links with per-user join-request links generated through Telegram's `createChatInviteLink` API. The starter keeps link generation in one clearly marked function.

## User flow

1. `/start` gives the user's own referral link and explains that one genuinely new person must start the bot using it.
2. The new friend starts using the deep link. Existing bot users, self-referrals, and repeat referrals do not count.
3. After a qualifying referral, the bot sends the Official Channel join instruction.
4. The user joins the Official Channel. The separate approval bot approves the request.
5. The user presses **Try Again**. This bot checks actual membership; a pending request is not enough.
6. If membership is confirmed, the bot sends a Direct File Channel join-request link.
7. The admin manually approves the file-channel request.
8. Access expires 30 days after the file-channel join request timestamp. Day 30 warning, then 3-day grace period; on day 33 the member is removed and immediately unbanned.
9. The user can renew only after bringing a different, previously unused genuine new referral.

## Notes / production hardening

- Keep the process running continuously or run it under systemd/Docker/a process manager.
- Back up the SQLite database.
- The scheduler checks expiry periodically, so it survives restarts because timestamps are stored in the database.
- Telegram membership status and join-request event handling require the bot to be an administrator in the relevant channels.
- The file-channel join-request timer starts when the request is received, as requested. This means time waiting for manual admin approval is included in the 30 days.
- A revoked invite link cannot be used for new joins, but revoking it does not remove users who already joined.
- This is a starter implementation. Test in private test channels before using your real channels.


## Referral chain behavior (confirmed)

Every new user follows the same process independently:
- User A shares A's personal link with new user B.
- B starts the bot through A's link. A receives one successful referral.
- B receives B's own personal referral link and must invite a different new user C.
- C starts through B's link. B receives one successful referral.
- The chain continues the same way for every new user.

A referral is counted only once per Telegram account, only on that account's first-ever bot start through a valid referrer deep link. Self-referrals and repeat starts do not count. Existing users who send `/start` again only see their current status; their referral process and validity are not reset.

### Exact user-facing referral instruction

Tamil:
> உங்கள் Referral Link-ஐ நண்பருக்கு அனுப்புங்கள். உங்கள் நண்பர் அந்த Link மூலம் நமது Bot-ஐ முதல் முறையாக Start செய்தால் மட்டுமே உங்களுக்கு Direct File Channel Join Link கிடைக்கும்.
>
> ஒரே நண்பரை மீண்டும் Referral செய்ய முடியாது. ஒவ்வொரு முறையும் புதிய நண்பர் தேவை.

English:
> Share your referral link with a friend. You will receive the Direct File Channel Join Link only when your friend starts our bot for the first time using your referral link.
>
> You cannot refer the same friend again. A different new friend is required each time.


## Count start rule
Join/Leave counts begin when the bot is first started with count tracking enabled. Historical joins/leaves before tracking starts are not included. Counts are stored persistently and continue after redeploy/restart. See `ADMIN_FEATURES_SPEC.md` for the complete admin, backup/restore, and broadcast requirements.

Admin display clarification: show separate current joined-member totals for Official Channel and Direct File Channel. A user is counted only after Telegram confirms actual membership in that particular channel; `/start` alone and pending join requests do not count.

Final admin dashboard format is documented in `ADMIN_FEATURES_SPEC.md`: Bot Start By User Count, Direct File Channel Joined/Left, and Official Channel Joined/Left. Bot Start count is unique users only; repeated `/start` does not increase it.
