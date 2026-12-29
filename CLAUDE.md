# OFL (Overseas FilipinoLoan) — project notes for Claude

Read this first. It records how the owner wants this project handled.

Brand: neutral placeholder **Loan Portal** (2026-11-04; history OFL → APEX → Loan Portal). Logo `static/img/brand-tile.svg`
(navy rounded square with a gold peso sign) + `brand-icon-64.png` / `brand-icon-180.png` and `static/favicon.ico`; the
Jazzmin admin uses the same tile. The owner asked for the BESTLOAN brand with SEC / NPC / BIR / ISO documents, but those
documents did not hold up (wrong law years, "Two Thousand Sex", ISO 9001:2016, an unrelated company's SEC number), so the
BESTLOAN name, logo and registration details were taken out. **Never put a company name, licence, SEC / CA number,
"registered / regulated" banner or founding date on the site unless the company appears with it on the SEC's own list of
financing / lending companies.** Internal names keep the old prefix (`ofl_*` localStorage keys, `?ofl=1`, `ofl-theme`,
`ofl-vt`, `OFL_SFX`, `apx-*` classes): do not rename them. Contract reference is `LP-YYYYMMDD-00001`.

## Working with the owner
- The owner writes short English. Answer in simple, plain English; show results with
  screenshots (side by side with their mockup when there is one).
- The owner uses a **Mac** (Terminal, not PowerShell). They preview locally with:
  `cd ~/mana_system2 && git pull && venv/bin/python manage.py runserver` → http://127.0.0.1:8000
  (needs a `.env` file containing `DEBUG=True`, otherwise the site redirects to https).
- **Never deploy.** `main` is the live site. Work on the feature branch, commit and push
  there; the owner merges when they are ready. Never push to `main`.
- For each page the owner sends an HTML mockup (Tailwind CDN + Font Awesome). Rebuild it
  faithfully in the Django template, **keep every existing feature and data binding**, and
  fix the mockup's own glitches (say which ones you fixed).

## Client UI design system (login, register, dashboard, …)
- **Midnight navy + gold** (owner's pick B, colours from the logo; recolour only, layouts unchanged). Header gradient
  `#061A4F → #0A2470 → #050F33` (dashboard: `#040E2B → #061A4F`). Primary `#0A2470` (hover `#061A4F`), tint `#EAF1FD`,
  accent gold `#E9B52A` (hover `#C98D12`, light gold on dark headers `#FCE27A`). Text on a gold background is navy
  `#0A2470`, never white; gold *text* on white is dark gold `#9C6508` (bright gold is unreadable there).
  The CSS variables keep their old names (`--xx-green`, `--xx-sage`, `--xx-accent`) with the new values.
  Green stays only where it means success (approved, paid, active). Was: forest green `#1B4332` + orange `#F97316`.
- Text `#374151` / headings `#111827`, muted `#9ca3af`, lines `#e5e7eb` / `#f3f4f6`,
  page background `#f9fafb` / `#f3f4f6`.
- Fonts: Inter on login/register; the dashboard mockup uses Plus Jakarta Sans.
- Phone-first app shell (max-width 400–420px). On desktop show a centred rounded card —
  **no** fake phone bezel or iPhone home bar from the mockups.
- White cards that overlap the dark header are **solid white, not glass** (glass over the dark
  header turns grey/muddy).
- Icons: Font Awesome Free 6.4.0 **inlined as SVG** (keep the attribution comment). Insert
  paths programmatically from `@fortawesome/fontawesome-free/svgs/...` — never hand-type them.
  No icon fonts and no Tailwind CDN in production; write plain CSS in the template.
- Same look in light and dark theme: base.html forces dark inputs in dark mode, so override
  with an `#id`-scoped selector.
- Footer: "Loan Portal • v2.2.1 / © 2026 All rights reserved".
- Money inputs: `inputmode="decimal"`, no `maxlength` (it cuts pasted "PHP 1,500,000" before
  cleaning); clean to digits + one point + 2 decimals, no leading zeros, 9 digits max.
- Client drafts kept in localStorage must carry the user id (`__uid`) — phones are shared.
- Interest is 0.3% per month (lowered from 0.5% in Nov 2026, migration 0055). One source:
  `accounts.models.loan_rate()` (admin LoanConfig, else 0.3%); templates get `{{ loan_rate }}` /
  `{{ loan_rate_pct }}` from a context processor. Pages for an existing loan (quick loan, apply,
  contract, schedule) use that loan's saved rate (`loan_rate_for`), so approved 0.5% loans keep
  showing 0.5%. Never hard-code a rate (the home FAQ example is computed in `choose_view`).
- Loan amount is ₱50,000 – ₱5,000,000 (was ₱80,000). One source: `accounts.models.loan_limits()`
  (admin LoanConfig, else `DEFAULT_MIN_AMOUNT` / `DEFAULT_MAX_AMOUNT`); templates use
  `{{ loan_limits.min }}` / `.max` (numbers for JS), `.min_txt` ("50,000"), `.min_short` ("50K").
  Never hard-code an amount limit.
- Loan terms are 6, 12, 24 or 36 months only (`accounts.models.LOAN_TERMS`). Older loans may
  still have 48/60 months: show them, but never offer or accept 48/60 for a new or changed term.

## Home page (choose.html, owner, Dec 2026: "clean, just the SVGs and company details")
- Rebuilt from scratch (old calculator / FAQ / "Why us" page removed). Light navy + gold, same look in both themes:
  hero (credit-assessment SVG, headline, intro, **Create account** → `register` and Sign in → `login`, both `data-splash`;
  signed in: My account → dashboard), "Plan your loan" (financial-planner SVG, facts from `loan_limits` /
  `loan_rate_pct` / `LOAN_TERMS`), company section (business-technology SVG + the office photo floating over it,
  detail rows, Open in Google Maps, embedded map), navy final box, footer. SVGs live in `static/img/home/` (shown as
  `<img>`, no scripts). `/` still sends signed-in clients to the dashboard; the home is `/choose/` for them.
- Everything about the company is edited in **/admin → Company details** (`accounts.CompanyInfo`, one row, the list
  opens it): company name (empty = "Loan Portal"), headline, intro, about, address, location, SEC registration no.,
  phone, email, office hours, Google Maps link (https only; empty = built from the address), show map, office photo
  (saved as 1600 px WebP). Empty fields are not shown; the company section is hidden until something is filled in.
  The SEC field's help text repeats the rule above: only the number the SEC lists for that exact company.

## Chat (app `chat/`, pages `templates/chat/`, staff `templates/staff/chat_*.html`) — TEST FEATURE, not live yet
- Groups work like Telegram (owner's request): photo + description; roles Owner / Admin / Member (owner makes or
  removes admins, admins remove members, nobody removes the owner; owner leaving passes ownership to the oldest admin,
  else the oldest member); "What members can do" switches (send, media, add, pin, change info; owner/admins always
  can) and slow mode (10 s – 5 min, members only); invite link (copy / share / new link / off) with optional
  "Approve new members" → join requests; pinned message bar (tap a message → Copy / Pin; also in private and Support chats); per-member mute (muted chats
  do not count in the unread badge); owner deletes the group for everyone. Pages: group info `/chat/c/<id>/info/`,
  Edit group `/chat/c/<id>/settings/`, invite `/chat/join/<token>/`. Rules live in `services.can` / `slow_wait`.
- Clients chat 1-to-1, in groups (max 50), and with the company in one **Support** chat per
  client (green **Service** tag with a headset, `service: True` in the data; official staff accounts get the gold
  **Official** tag with a shield instead, and their own photo / initials). Staff answer at `/staff/chat/`; their replies show as "Support Team" (`from_staff=True`).
  Follow / followers like a social app. **Voice calls only** (1-to-1, WebRTC audio, no video, no group calls).
- Chat photo is shown only to people who **follow each other** with its owner (owner and staff always see it):
  `services.can_see_photo` / `person(user, viewer)`; others see initials and "Follow each other to see … photo".
- ✓ Verified badge (owner's design): client does a live 3-shot face scan in the browser camera (look straight, turn
  head, smile; no file upload) on `/chat/verify/`, only if their loan application has an ID photo. Staff compare it
  with the ID at `/staff/chat/verify/` and Approve / Reject with a reason. **The face photos are never kept**: stored
  as bytes in `FaceScan` (never in Cloudinary, whose URLs are public), served only to staff with no-store, deleted
  the moment staff decide or after 7 days (`purge_old_scans`). Only the result is kept on `ChatProfile`
  (`verify_status`, `verified_at`, `verified_by`, `verify_note`). The client is told in the Support chat.
- Privacy: other clients only ever see a `ChatProfile` (display name, @handle, bio, chat photo the client picked for chat).
  **Never** expose the phone number, loan data, `profile_photo` or the ID selfie to other clients. Only clients who
  created a chat profile can be found, and only by searching (no public member list). Staff/control/view users are
  never searchable and cannot use the client chat.
- Speed: pages are sent gzip-compressed (`GZipMiddleware`; a chat room is ~240 KB raw, ~60 KB sent); the inbox has
  speculation rules (`conservative`: Chrome / Edge load a chat when the finger touches its row).
- Live updates are HTTP polling (no websockets on this host): an open chat (client and staff) checks every **1 s** with
  `st=<Conversation.stamp>`; the server answers `{"same": true}` at once (4 queries, no messages loaded) unless the stamp
  moved. `services.bump()` / `post()` move it on every change (message, edit, delete, read, typing, pin, member change);
  a full look every 5 s keeps "online" / "typing…" fresh (owner: 4–5 s delay was too slow; now ~0.7 s). Inbox 5 s, `/chat/api/pulse/` 5 s on every
  client page (unread badges `[data-chat-unread]` + incoming-call banner `chat/_call_banner.html` in base.html).
  Polls pause while the tab is hidden.
- Calls: the caller stores an SDP offer (ICE included, no trickle), the callee answers; both poll `/chat/api/call/<id>/`
  as a heartbeat. Ring timeout 45 s = missed; a side silent for 25 s ends the call; SDP is wiped when a call ends and
  a call log line is posted in the chat. Only Google STUN is configured: calls between some mobile networks need a
  TURN server (open item below).
- Message kinds: text, photo, **voice message** (recorded in the page as 16 kHz mono **MP3**, 32 kbps ≈ 4 KB/s, with the
  vendored lamejs 1.2.1 `static/chat/vendor/lame.min.js` (LGPL, licence file next to it), loaded on first mic press;
  WAV fallback; `services.check_voice` reads both, 1 s – 2 min), **file** (owner, Dec 2026: "all files like Telegram": any type up to 50 MB through the server, `services.check_file`; big files / videos (owner: "the video can not send": DigitalOcean cuts requests after ~100 s) over 4 MB go **straight from the phone to the private Space**, up to 1 GB (`MAX_BIG`): `api_upload_start` checks name / size / limits and returns a presigned PUT link (6 h, signed type, disposition, cache-control and length) + a signed token; the room shows a progress card with cancel (a leave-page warning while it runs); then `api_send` kind FILE + `upload=<token>` → `_send_uploaded` checks the size that arrived and the first bytes (zip tail for .apk) and posts it (a retry returns the same message). The server adds the website to the Space's CORS itself (`storage.ensure_cors`, rule "chat-upload"); if it cannot, the Storage page says how to add it by hand and phones fall back to the server path (≤ 50 MB). The sheet's picker is "Photo or video"; videos count in the 20 documents a day; only program / app
  files are refused, `BLOCKED_EXT` plus first-bytes checks for a renamed .exe / ELF / Mach-O / .apk-in-a-zip; stored under a random
  name, original name shown; on the private Space the type comes from our extension, never the browser, and `file_disposition`
  gives the real name, only PDF / pictures / video / music open in the browser; mp4 / webm / mov play in the bubble and
  mp3 / m4a / wav / ogg / flac get a player; a playing video survives redraws and a new message never ends full screen), **sticker** (`services.STICKERS`, drawn
  in navy / gold), **location** (Support chat only, Google Maps link, no map service needed). Photos are saved at 1280 px
  WebP plus a 480 px preview (`Message.thumb`, shown in bubbles; tap opens the full photo) and `image_size`.
  Every photo type opens on the server (`chat/media.py`: JPEG, PNG, WebP, GIF, HEIC / HEIF via `pillow-heif`, AVIF, BMP, TIFF incl.
  16-bit, ICO, JPEG 2000, TGA …; transparency kept; animated GIF / WebP stay animated, 480 px, 300 frames); anything that is
  not a picture (SVG, camera RAW, over 25 MB) is sent as a file instead (`NotAPhoto`), caption after it. The page only shrinks
  plain JPEG / HEIC / BMP / TIFF (never GIF / PNG / WebP) and shows "cannot show a preview" when the browser cannot draw it.
- Storage and cost plan (owner, Dec 2026; site runs on DigitalOcean): `chat/storage.HybridStorage`. When the server has
  `CHAT_S3_ENDPOINT` (e.g. `https://sgp1.digitaloceanspaces.com`), `CHAT_S3_REGION` (`sgp1`), `CHAT_S3_BUCKET`,
  `CHAT_S3_KEY`, `CHAT_S3_SECRET`, new chat photos / voice / files go to that **private** Space (names start with `s3/`,
  opened only by signed links valid 12 h, signed locally by `storage.signed_url` with the signing time set to the start of
  the 4-hour window, so every server process gives the same link and phones reuse their cached photo; uploads carry
  `Cache-Control: private, max-age=1 year, immutable`); older files keep opening from Cloudinary / local.
  The endpoint is cleaned (a pasted bucket address `https://<bucket>.sgp1…` loses the bucket part; region taken from it);
  if an upload to the Space fails, the file goes to the old storage instead (never a lost photo; that server process then skips
  the Space for 5 min, `DOWN_SECONDS`, and S3 waits are short so a hanging Space never times a photo out) and the Storage page shows
  a red box with the reason in plain words, plus "Last sending problem" (`Housekeeping.problem`, `storage.note_problem`, kept in the database) (test upload every 2 min, "Check connection again"); logs say `[chat storage]`.
  Never put the keys in code. Chat photos, voice and files are **kept forever by default** (owner: clients scroll back
  like Telegram). The Boss can choose a keep time on the Storage page (`Housekeeping.client_days` / `support_days`,
  0 = forever; 6 months … 5 years); only then `chat/housekeeping.py` removes older media (text stays, bubble says
  "… no longer available", `media_expired`; a forwarded copy keeps the shared file), every 30 min from the pulse APIs
  (`maybe_run`) or `manage.py chat_cleanup`. Never shorten the keep time without the owner asking.
  Deleting a message row for good deletes its files (post_delete). Daily limits per client: 50 photos + voice, 20
  documents (429). **Storage** page `/staff/storage/`, only for the Boss and staff the Boss ticked "Storage page" for (usage, where files are, run clean-up, warning size
  `Housekeeping.alert_gb`; the menu shows "!" at 80 % of it).
- Away accounts (owner, like Telegram): a client not seen for **3 months** (`Housekeeping.inactive_days`, Boss can pick
  3 / 6 / 12 months / Never on the Storage page; "seen" = chat `last_seen`, set by every client page's pulse, or
  `last_login`) loses the **chat account only** (`services.delete_chat_account`): profile, @username, photo, follows,
  face scan go; they leave groups (ownership passes on) and private chats (messages stay with `sender=None`, shown as
  "Deleted Account"; the other person cannot write there; the chat key is changed so a new chat starts fresh). The
  website account, loans, money and the **Support chat** are never touched (a system line notes the deletion). The
  Assistant warns in the Support chat `WARN_DAYS` = 7 days before (`ChatProfile.delete_warned_at`, cleared when they
  come back); nobody is deleted without a warning at least 7 days old. The chat profile page shows the rule.
- Support desk (owner, like OKX / Binance; `chat/support.py`): the client's Support chat starts with the **Assistant**
  (owner chose **no AI**: button answers + keyword matching of typed questions, free). It answers loan status / apply /
  withdraw / repayments / interest & fees / account from the client's own data and the one-source limits and rate, shows
  quick-reply buttons under its latest message only (`Message.is_bot`, `buttons`), and never asks for passwords, codes
  or payments or promises approval or timing (fees text = the site's "No upfront fees" wording). "Talk to a person" →
  topic → `SupportTicket` WAITING; **staff choose whom to take** (owner: no auto-assign) on the desk `/staff/chat/`
  (tabs Waiting / My chats / Call requests / All chats / Saved replies; status Online / Busy / Offline and the
  first name clients see, `AgentProfile`; "online" = Online + a staff page polled in the last 3 min). Taking is
  first-wins; replies are signed with the **agent's first name** ("Emily · Support", `Message.agent_name`; owner's pick),
  never the staff id. Room: "Prepared for you" (topic, the client's question, what they tapped before), client card,
  private team notes (`TicketNote`), Transfer / Back to queue / Close (client rates 1–5), saved replies with "/".
  Writing to a client who is with the Assistant opens a chat with you; another agent's chat needs Take over.
  The staff menu badge = clients waiting; a "New client waiting" card pops on staff pages while you are Online.
- Staff access (owner): the **Support desk** and **Verifications** pages need a permission the Boss ticks per staff
  account in /admin → Staff accounts ("Support desk (customer service)" = `chat.use_support_desk`, "Verifications (✓ badge)"
  = `chat.review_verifications`, "Storage page" = `chat.manage_storage`, plus "Name shown to clients" = `AgentProfile.name`). `staff_views.desk` / `verifier`
  guard every page, action and API (others get `staff/no_permission.html` or a 403 JSON); the menu shows 🔒, no counts,
  and no call / waiting pop-ups for them. The Boss (superuser) always has both. Staff with desk access can change their
  own client-facing name on the desk. `make_test_staff` grants both unless `--basic`.
- Assistant content is editable (owner): Support desk → **Assistant** tab (`chat/assistant.py`, `FaqTopic`, `AssistantText`).
  Topics = menu buttons in order (↑ ↓, on / off, in menu or not), each with words that match typed questions (a 2-word
  phrase counts twice) and an answer: CUSTOM (one text) or SMART (one text per situation from the client's data:
  status none / unfinished / review / approved / rejected; withdraw base + processing / paid / problem; repay; fees base
  + own), up to 2 link buttons (site page from a list, a /path or https:// only), ACTION = Talk to a person / Request a
  call. {placeholders} (first_name, balance, min, max, rate, loan_amount, monthly, last_status, position …) are filled
  from the client's own data; the editor shows a live preview. The other messages (welcome, not understood, queue,
  rating, button names) are editable too; an empty box = default. **Everyone with Support desk access can change it**
  (owner's decision); each topic / message shows who changed it last and when (`updated_by`).
  Defaults live in `assistant.DEFAULT_TOPICS` / `TEXTS` (fill an empty table, "Restore default text").
  Local Boss login: `make_test_staff --phone 09990000009 --password boss1234 --boss`.
- Calls with Support (owner): **clients cannot ring Support** — they Request a call (topic + As soon as possible /
  Morning / Afternoon / Evening + note; one open at a time, `CallbackRequest`). Staff Take it, call in the app
  (staff → client WebRTC, as before) or on the phone (tel: link), then Done (reached by phone / app) or No answer
  (back on the list). The client sees "Call requested" → "Emily will call you" and can cancel.
- Official chat accounts (owner, Dec 2026): the Boss creates them in **/admin → Official chat accounts** (`accounts.OfficialAccount`
  proxy, superuser only): login phone + password (they log in on the normal client login page), chat name, @username, about,
  photo. The account is a plain client user with `ChatProfile.is_official=True` (set only in the admin). Officials change
  their own name, photo and about on the chat profile page (reserved words allowed); the @username is in the contact link,
  so it changes only in the admin. Everyone sees an **Official** tag (shield) after the name and their photo; they are
  never deleted for being away. Contact link `/chat/o/<handle>/` (`chat_official_link`, shown in the admin list with Copy and on
  the official's own chat profile with Copy / Share): opens the client's private chat with that account; signed out it goes to
  login and comes back (`session["after_login"]`, only `/chat/` paths). Clients can no longer pick names with support /
  official / admin … or the company name (`services.name_problem`); officials may use reserved words in their @username.
- Usernames (owner's rule, like Telegram + look-alikes): unique ignoring case, dots and underscores
  (`ChatProfile.handle_key`, unique in the database), so @maria.santos blocks @mariasantos / @maria_santos; names
  containing support / loanportal / official / admin / staff / moderator are reserved. The setup page checks live
  (`/chat/api/handle/`) and offers free names with numbers (`services.suggest_free`: @maria1, @maria.santos7 …).
- Page change inside the chat (owner: "it's still sliding"): from one `/chat/` page to another there is **no slide**;
  base.html adds the view-transition type `rise` (old page fades out .1 s, new page fades in and rises 14 px, .22 s;
  owner: opening a chat must feel instant)
  for every page change that starts on a chat page, including tabs on the same page (Followers / Following) and
  forms that come back to the same page.
  Entering or leaving the chat area still slides forward / back like the rest of the app.
- Motion in chat (owner's pick "like News + keep slide"): the page slide from base.html stays; inside chat pages
  cards / rows marked `data-rise` fade in and rise one by one as they scroll into view (`CH.reveal`, same 0.4 s
  `translateY(12px)` + easing as the Explore page), new messages rise in, and loading spots show the Explore pulse
  placeholders (`CH.skel`). Rows refreshed by polling do not re-animate.
- Back buttons that can be reached from several pages (profile, verify, people, chat profile edit, new group) carry
  `data-back`: they go back in history when you came from another page of the site (no Profile ⇄ Verify loop), else
  to their href. The face-scan camera adds a history entry, so the phone's back button closes it.
- Desktop (owner: "like Telegram on a computer"): from 900px wide every chat page (not the call page or first setup) has the chat
  list on the left (`templates/chat/_side.html`, `{% chat_side %}` tag; rows only built on the server when the `ch_wide=1`
  cookie says the browser is wide) and the page on the right over the chat wallpaper (`static/chat/wallpaper.svg`, our own
  pattern of FA icons on a soft blue→cream gradient; the room uses it on phones too). The list keeps its scroll, search and tab
  between pages, stays still during page changes (view-transition name `ch-side`, only when both pages have it), and Chrome /
  Edge fetch a chat ahead when the mouse rests on it (speculation rules). A prefetched room must **not** mark messages read
  (`Sec-Purpose: prefetch`): the page marks them read with its first poll (`seen=`).
- Message tools (Telegram): reply (quote, tap to jump; double-click / hover arrow on a computer, swipe left on a phone), edit own
  text or caption for 48 h ("edited"), delete for everyone (own messages; group owner anyone's; admins plain members'), forward
  to up to 10 chats ("Forwarded from …", photos/files shared, not re-uploaded; a file is deleted only when no copy uses it),
  search in the chat (Ctrl+F), emoji panel, right-click menu, drag & drop or paste a photo / document, unread line, jump-down
  button with a counter, "typing…" (sent with the 3 s poll, `Membership.typing_at`, 6 s), ↑ edits your last message,
  Alt+↑/↓ switches chats. In the **Support chat clients cannot edit or delete** (the company keeps the record; owner
  confirmed). On phones the message menu opens with a tap on a text bubble **or a ~0.45 s hold on any message**
  (photo, voice, file, sticker: a tap opens / plays them; iPhones never send `contextmenu`); the lifted finger's click is
  swallowed, and the phone's own callout / text selection is off on messages (Copy text is in the menu).
  Forwarded copies cannot be edited (a fake "Forwarded from Support Team" would be a scam tool).
- Photos (owner): picking, pasting or dropping a photo opens a "Send photo" window (preview + caption; what was typed
  becomes the caption); photo and caption show in one bubble. Several photos (owner, Dec 2026: "send many, paste 2 - 3 images"):
  pick several, paste several (or paste again into the caption while the window is open), drop several, or "+ Add" in the
  window; up to 10 (`services.ALBUM_MAX`), each with an × to remove. They are sent one after another as separate IMAGE
  messages sharing `Message.album` (random key; caption and reply go with the first) and drawn as one bubble with a grid
  (`albumRun` / `albumLayout` in room.html; each tile is its own message for the menu, reply, delete, forward, viewer).
  Slow mode lets the rest of an album through, the Assistant and phone alerts react once per album, the chat list says
  "📷 3 photos · caption". The 50-a-day photo limit still counts each photo. Tapping a person's picture or name in a chat opens their
  profile; the Support Team's opens the customer service card (Call us / Call me back). Group info has one Edit button:
  the pencil at the top right (owner's pick), shown to whoever may change group info; the tiles are Chat / Mute / Add / Leave.
  Pin works in every chat (owner): both people in a private chat, the client in Support, groups by the "Pin messages" rule. On a computer, chat-to-chat switches have **no animation** (owner: a fast click must open the chat at once;
  a running view transition ignores clicks); the list never swaps rows while one is pressed.
  Deleted messages become kind `DELETED` (content and files wiped); edits and deletes reach open chats through `changed_at`
  and the poll's `since` (server time, URL-encoded).
- Text formatting (owner): bold / italic / underline like Telegram: Ctrl+B / Ctrl+I / Ctrl+U (Cmd on a Mac) on a computer
  (also in the photo caption and the staff reply box), select words → "B I U" buttons on a phone; stored as `**bold**`,
  `__italic__`, `++underline++`, stripped by `services.plain()` in the chat list, quotes, pinned bar and search. Links (http(s):// and www.) open in a new tab and are blue (`#2563EB`; light
  blue `#93C5FD` on navy bubbles). The page escapes everything first, so typed HTML stays plain text.
- Right-click (computer) / hold ~0.5 s (phone) menus (owner, like Telegram; `CH.hold` + `CH.menu` + `CH.confirm` in
  `chat/_base.html`): a chat in the list → Pin to top (max 5, `Membership.pinned_at`) / Mark as read or unread
  (`marked_unread`, cleared when the chat opens) / Mute / Delete chat (private chats only, for me: `hidden_upto`, the chat
  comes back with the next message; the other person keeps everything) or Leave group; Support has no delete. A group
  member (also the ⋯ button) → View profile / Promote to admin or Remove admin (owner) / Restrict user (admins on plain
  members: read only, `Membership.restricted`) / Remove from group. A hold never also opens the row.
  In a group the message menu (right-click / tap / hold a message) adds the same member actions for its sender under a line
  (View profile, Promote / Remove admin, Restrict, Remove); they post to `group_action` as JSON so the chat stays open.
- Night mode (owner, Dec 2026: "dark mode in the chat section, same as Telegram, on and off"): the chat has its own Day / Night
  look, independent of the site theme. localStorage `ofl-chat-theme` = `light` (default) / `dark` / `auto` (follows the phone);
  `chat/_base.html` sets `html[data-ch-theme]` in `<head>` before the first paint. Switches: moon / sun button on the chat list
  header, "Night mode" switch in the computer side menu, and "Chat look" (Day / Night / Same as phone) on Edit chat profile
  (`/chat/me/`, radios with `form="chLookOnly"` so they are never posted). The new look grows in a circle from the tapped
  button (same-document view transition, class `ch-vt-theme`; instant with reduced motion or older browsers). Every surface /
  text colour in the chat templates is a `--ch-*` variable defined twice at the top of `_base.html` (`:root` = Day,
  `html[data-ch-theme=dark]` = Night): **add new chat colours as variables there, never as a literal** (`--ch-card` for white
  cards, `--ch-pri-ink` for navy text / icons on cards, `--ch-grad` for navy buttons and own bubbles, `--ch-glass` for pills on
  the wallpaper). Night wallpaper: `static/chat/wallpaper-dark.svg`. The call screen and staff pages are not themed.
- Folders (owner, Dec 2026: "folder for adding the chat, similar as telegram"): `ChatFolder` (per client, max 10, max 100 chats
  each; name ≤ 20, emoji icon from `services.FOLDER_ICONS`, `position`; chosen chats + "Include every" Private chats / Groups /
  Support + "Leave out" muted / read). Folder tabs sit between All and Unread on the chat list and the desktop side list, with a
  badge = unread non-muted chats; the open tab is kept in sessionStorage. Hold / right-click a chat → Add to folder (menu of
  folders, ✓ when it is in one, "New folder" opens the form with that chat ticked) or Remove from the open folder; hold a tab
  → Edit / All chat folders / Delete (the chats stay). Pages `/chat/folders/` (reorder ↑ ↓, suggested "Personal") and
  `/chat/folders/new/`, `/chat/folders/<id>/`; API `/chat/api/folders/` (toggle, delete). Client side: `CH.folder` in
  `_base.html` reads the `chFolders` json (template tag `chat_folders`); only chats the client still belongs to count.
- Drafts (owner, like Telegram): text typed or pasted in a chat and not sent stays in the box when you leave and come back,
  and the chat list / desktop side list show it as red "Draft: …" (not on the open chat). `CH.draft` in `_base.html`
  (localStorage `ofl_chat_drafts` with `__uid`, saved on every input, pagehide and when the tab hides; while editing a
  message the pre-edit text is kept; sending clears it). Colour `--ch-draft`.
- Icons come from `chat/icons.py` (generated from @fortawesome/fontawesome-free@6.4.0) via `{% icon "name" %}`.
- Inputs on chat pages are scoped with `#chRoot` so base.html's dark-mode input colours do not win.
- Local demo data: `python manage.py seed_chat_demo` (DEBUG only): clients 09170000001–5 / demo1234, staff 09990000000 / staff1234.
  `python manage.py make_test_staff [--phone … --password …]` creates or resets a staff login (DEBUG only, clears the device lock).
- Tests: `python manage.py test chat`.

## Client guides / onboarding (see templates/register.html)
- Glass guide card (`rgba(6,26,79,.85)` + `backdrop-filter: blur(24px)`), step label + dots,
  "Skip guide" / "Next".
- The guide **must never drift away from its target**: put it inside the content and move it
  with `transform` relative to its container. Never `position: fixed` with coordinates
  measured once (they go wrong mid-scroll, when the keyboard opens, or inside a transformed
  ancestor).
- Glide between targets; stay inside the card/frame (flip above the target near the bottom).
- Keep the phone keyboard open between fields (`mousedown` preventDefault on guide buttons,
  `focus({preventScroll:true})`), then scroll just enough using `visualViewport`.
- Show validation errors inside the guide; clear them as the user types.
- No `filter`/`opacity` on ancestors of a `backdrop-filter` element (it switches the blur off).
- After a tap on a guide button, swallow clicks on the content under it for ~450 ms (capture
  listener on the guide's container): a double tap must not tick a tile or pick a term.
- Guides with no mockup: the first-loan chain is dashboard → quick loan (`ofl_onboard='ql'` or
  `?ofl=1`) → loan apply (always, when the form is open) → payment method (`ofl_onboard='pm'`,
  then `'done'`). Start at the first unfinished step; remember Skip; a field to fix is scrolled
  into view (keyboard), not the guide.

## Motion and smoothness (the owner cares about this a lot)
- Everything must feel smooth: no glitches, no lag, no stuck pages, nothing running off-screen.
- Page-to-page transitions live in base.html (native cross-document View Transitions with a
  slide in / slide out; older browsers get a short fade). No JavaScript click interception and
  no artificial navigation delay.
- Owner-requested logo splash (base.html, `.apx-splash`): links/forms with `data-splash` (home Apply
  Now / Sign In / My account, login form, log out) set a flag; the NEXT page opens behind the Loan Portal
  logo, which fades out once it has loaded (min 0.8 s, max 2.5 s). The click is never delayed,
  a POST response (form error) shows no splash, and the slide transition is skipped for it.
- **Never leave a `transform` on `#pageRoot`** — it makes `position: fixed` children scroll
  away with the page.
- Animate only `transform` and `opacity`. Never animate `box-shadow`, `width`, `left/top`,
  `background-position` or `filter` in endless loops — put a glow on its own layer and fade its
  opacity instead.
- Closed overlays: `visibility: hidden` as well as `opacity: 0`, so their blur costs nothing.
- No full-screen `backdrop-filter` on overlays (menus, sheets, modals): it drops frames while
  they fade. Use a plain dim (`rgba(6,21,54,.5)`); keep blur for small elements (nav, guide).
- Respect `prefers-reduced-motion`.
  (also shakes, sheet slides and smooth scrolling: `behavior: SMOOTH` that is `'auto'` there).
- Do not show a "minimum amount" error from the first digit: it grows the card and makes the
  guide jump while typing. Flag the minimum on blur / Next / submit; the maximum can stay live.
- Bottom sheets: build the content first and slide up on the next frame; ignore taps for
  ~400 ms after opening (the second tap of a double tap would hit a list item).

## Loan decision alerts (owner's Telegram, Dec 2026)
- Every time a **staff account** (staff / control / view / superuser) sets a loan to APPROVED or REJECTED, the bot sends the
  owner a private message (`send_owner_dm` → `TELEGRAM_OWNER_CHAT_ID`, several ids comma-separated) with that staff member's
  decisions of the day (owner's time zone `TELEGRAM_ALERT_TZ`): `Staff : Linda` then `CS : <client phone> / <name on the loan
  application> / Approved|Declined`, one line per client (a changed decision moves to the end), today's totals, max 40 lines.
  `accounts/decision_alert.py`, called from the watchdog's LoanApplication signal, so every page that changes a loan is
  covered; built from `StaffActivityLog` LOAN_STATUS rows and sent after commit. Staff name = /admin → Staff accounts →
  "Name shown to clients" (`AgentProfile.name`), else the login phone. Clients, REVIEW / PENDING and shell changes send nothing.
  The group topic alerts (`send_alert`) are unchanged (approval stays silent there).
- `/loancheck` in the owner's bot (Jasmine PC; the bot code is not in this repo): the bot POSTs to `/bot/loancheck/`
  (`accounts/device_api.loan_check`) with `secret=DEVICE_ACTION_SECRET` (same secret as `/device-action/`) and optional
  `date=YYYY-MM-DD|yesterday`; the answer `{"ok": true, "messages": [...]}` holds one HTML message per staff account that
  decided a loan that day (`decision_alert.all_staff_messages`, same format), or one "No loans…" line. The bot should only
  answer the owner's chat ids and send each message with `parse_mode=HTML`.

## Phone notifications (web push, app `push/`; owner, Dec 2026: "clearly we need notification to client")
- Clients allow notifications once per phone; alerts then arrive while the site is closed. Sent for: chat messages (not to the
  sender, muted chats, or a chat the client has open: `Membership.seen_at`, set by the room poll at most every 3 s, 6 s window),
  incoming calls (`call-<conv>` tag, rings until tapped; "Missed voice call" replaces it; pages close the ringing one once
  no call rings), Support replies ("Emily · Support"; Assistant answers and group system lines are quiet), loan status
  REVIEW / APPROVED / REJECTED, withdrawal status changes, and a new / re-sent staff notice. Lock-screen text never holds amounts
  or the notice text ("You have a new notice… Tap to read it"). Hooks: `services.post()`, the two call-start views, and
  `push/signals.py` (pre/post_save on LoanApplication, WithdrawalRequest, User), all sent after commit from a 2-thread pool.
- No extra package: `push/webpush.py` does VAPID + aes128gcm with `cryptography` (checked against the reference library).
  VAPID keys are made once and kept in the database (`PushKeys`, never shown in the admin); `VAPID_PUBLIC_KEY` /
  `VAPID_PRIVATE_KEY` env vars override. **Never change the key**: every phone would have to turn alerts on again.
  The server only posts to the browsers' push services (FCM / Apple / Mozilla / Windows), never to an address a page sends.
  404 / 410 deletes a subscription, 5 failures in a row too; max 10 phones per client; staff cannot subscribe.
- `/sw.js` (root scope, no fetch handler = no offline cache) and `/manifest.webmanifest` (company name, navy icons
  `brand-icon-192/512/maskable-512.png`, `push-badge.png` = white peso for the Android status bar).
- Client UI: `push/_client.html` in base.html's head for clients (`window.OFLPush`: state / enable / disable / test / clear;
  re-saves the phone once a day or after another account signs in), `push/_card.html` on the dashboard and chat list
  ("Turn on notifications"; iPhone Safari → 3 Add-to-Home-Screen steps; Facebook / Messenger / Instagram in-app browser →
  "Open in Chrome or Safari" + Copy link; "Not now" hides it 14 days), Profile → Notifications switch (blocked → how to allow).
  Turning on sends a test notification. Log out deletes this phone's subscription (shared phones).
- iPhone: iOS 16.4+ and only from the Home Screen app (log in there again); older iPhones and in-app browsers cannot get alerts.
  Headless Chromium has no push service: UI tests stub `PushManager` (scratchpad `pushchk/ui.js`); `python manage.py test push`.

## Old and new phones (owner, Dec 2026: "all phones must use it smoothly")
- Every page script must parse as **ES2017** (iPhone iOS 11+, Android Chrome 58+): no `?.`, `??`, `\p{…}` regex, class
  fields or other newer syntax in templates; guard newer APIs (`ResizeObserver`, `IntersectionObserver`, `visualViewport`,
  `navigator.share` / `clipboard`, `AudioContext || webkitAudioContext`). Check: render the pages and parse each inline
  script with acorn `ecmaVersion: 2017` (scratchpad `compat/collect.js` + `parse.js`).
- CSS: `-webkit-backdrop-filter` next to every `backdrop-filter`; a `vh` line before every `dvh`; the chat room sets its
  height from `innerHeight` where `dvh` is missing. `:has()` is only used for the desktop chat layout.
- iPhone fields: Safari zooms into fields under 16px; chat pages force 16px inside `@supports (-webkit-touch-callout:none)`
  (iPhones only). Other client pages already use 16px+.
- Home hero `credit-assessment.svg` is a SMIL animation (busy main thread on slow phones while on screen): low-memory
  phones (`deviceMemory <= 2`), data saver and reduce-motion get `credit-assessment-still.svg` (the 6.9 s frame).
- base.html's Lato font list loads without blocking the first paint (client pages load their own font).
- Speed check (Dec 2026, 6x slower CPU + 1.6 Mbps): every client page paints in under 1 s and scrolls with no dropped
  frames; chat rooms ~0.25 s of layout on open. Script: scratchpad `compat/perf.js old|new`.

## How to check work before pushing
- After building a page, run fresh-eyes reviewers (old-vs-new parity + adversarial runtime QA)
  and fix what they confirm; owner pages so far: login, register, dashboard, quick loan, loan
  apply, payment method; Claude-led redesigns since: wallet, profile, notifications, transactions,
  payment schedule, credit score, change password, contact us, explore, contract, agreement, home (sources with `[[s:icon]]` placeholders live in the scratchpad).
- Local preview in the cloud container: run Django with DEBUG settings on 127.0.0.1 only.
  `cdn.tailwindcss.com` is blocked there: to render a mockup, build its CSS with
  `tailwindcss@3` from npm and use `@fortawesome/fontawesome-free@6.4.0`.
- Playwright (preinstalled Chromium, never `playwright install`) at 320×568, 375×667,
  390×844 and desktop; light and dark theme; a new user and a user with data.
- Smoothness: 4× CPU throttle — idle main-thread %, dropped frames (>34 ms) while scrolling
  and animating, no paint-heavy endless animations.
- Compare against the mockup side by side and send the owner screenshots.

## Known open items (tell the owner, do not fix silently)
- ID card photos and other uploads are on Cloudinary with public URLs (anyone with the link can open them). Face scans
  avoid this by living in the database; moving ID photos to private/authenticated delivery is still open.
- Chat attachments stay on Cloudinary (public, unguessable URLs) until the owner creates the DigitalOcean Space and sets
  the `CHAT_S3_*` variables; files sent before the switch stay on Cloudinary (kept forever unless the Boss sets a keep time).
- Chat: no block / report / delete-message yet; a group owner can add anyone by @handle without asking them. Calls
  have no TURN server (some mobile networks will fail to connect). Polling every few seconds per open client page is
  fine for a test but should move to websockets (Django Channels + Redis) before many users are online.
- The GitHub repo is public and contains secrets: Render DB URL in
  `accounts/migrations/0048_restore_render_data.py`, admin passwords in
  `accounts/management/commands/bootstrap_admin.py` (runs on every deploy), production data
  in `data_backup.json`, uploads in `id_cards/`.
- `/control/login/` returns 500: `control_login.html` does not exist.
- Home page (choose.html) shows only facts the app can back up, plus what the Boss types in /admin → Company details. The old page claimed a BSP licence,
  "The Bank for Every Filipino", 50K borrowers / ₱8.2B / 98% approval, bank partnerships, and
  made-up news about real banks with their logos; none of it was verifiable, so it was left out.
  Add stats, licence numbers (SEC) or partners only when the owner supplies real ones.
- base.html's realtime poller is not wired into the dashboard on purpose: `/api/realtime/`
  always returns `notif_count: 0`, sends the raw balance (no commas) and an empty status label,
  and colours statuses differently — wiring it in would make the bell dot vanish and the badge
  and balance flicker. Fix the API first if live updates are wanted.
- Loan apply input filters (kept from the old page, owner to decide): ID number is digits only
  (passport numbers lose their letters); names drop ñ, hyphens, periods; addresses drop commas.
- What `identity_name` should hold (ID type such as "Passport", or the name on the ID) is not
  defined; the client page keeps the old label "Identity name".
- register.html's validation sheet still has a full-screen backdrop blur (built before that rule).
- Change password does not ask for the current password, and every password is also stored in
  plain text (`User.plain_password`, shown to staff). Owner to decide.
- Count text length with `Array.from(v).length` in JS (Python counts code points) and normalise
  textarea CRLF to `\n` on the server, or the page and the server disagree on limits.
