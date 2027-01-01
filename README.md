# Study & Course Store Telegram Bot

A modular, production-ready Telegram Store Bot designed for digital courses, video lectures, PDFs, and channel memberships. Built with a **Dual Database Engine (MongoDB + SQLite)**, **Telegram Premium Custom Emoji Icons** on both messages and inline buttons, **Local Instant UPI QR Generator**, **3-Mode Force Subscribe (FSub)**, and a **Built-in Safe Clone Manager**.

---

## One-Click Deploy

> **Before clicking:** Fork or upload this repository to your GitHub account, and replace `YOUR_USERNAME/YOUR_REPO` in the URLs below with your GitHub `username/repository`.

### Deploy to Render
[![Deploy to Render](https://render.com/images/deploy-to-render-button.svg)](https://render.com/deploy?repo=https://github.com/YOUR_USERNAME/YOUR_REPO)

### Deploy to Koyeb
[![Deploy to Koyeb](https://www.koyeb.com/static/images/deploy/button.svg)](https://app.koyeb.com/deploy?type=git&repository=github.com/YOUR_USERNAME/YOUR_REPO&branch=main&name=study-store-bot&builder=dockerfile&ports=10000;http;/&env[BOT_TOKEN]=&env[ADMIN_ID]=&env[MONGO_URI]=&env[EMOJI_PACK]=&env[ENABLE_PREMIUM_EMOJI]=1&env[AUTO_DELETE_SECONDS]=40)

### Deploy to Heroku
[![Deploy](https://www.herokucdn.com/deploy/button.svg)](https://heroku.com/deploy?template=https://github.com/YOUR_USERNAME/YOUR_REPO)

---

## Environment Variables

When you click any of the Deploy buttons above, the platform will ask you to fill in these variables:

| Variable | Required | Default | Description |
| --- | --- | --- | --- |
| `BOT_TOKEN` | **Yes** | — | Bot token generated from `@BotFather`. |
| `ADMIN_ID` | **Yes** | — | Your primary numeric Telegram User ID (get it from `@userinfobot`). |
| `MONGO_URI` | Recommended | `""` | MongoDB Atlas connection URI. **Strongly recommended on Render/Koyeb/Heroku** so users, plans, and payments survive redeploys. Leave empty to use local SQLite. |
| `EMOJI_PACK` | Optional | `""` | Custom Emoji Pack link or short name (e.g., `MyPack` or `https://t.me/addemoji/MyPack`) to auto-import all custom emojis on startup. |
| `ADMIN_IDS` | Optional | `""` | Comma-separated extra admin numeric IDs (e.g., `111111,222222`). |
| `ENABLE_PREMIUM_EMOJI` | Optional | `1` | `1` = Enabled, `0` = Disabled. |
| `AUTO_DELETE_SECONDS` | Optional | `40` | Delay in seconds when Auto Delete is toggled ON in Admin Panel. |
| `LIFETIME_DAYS` | Optional | `36500` | Validity days displayed as "Lifetime". |
| `DB_FILE` | Optional | `1p006sk.sqlite` | SQLite database filename when `MONGO_URI` is not set. |
| `EMOJI_FILE` | Optional | `multi.txt` | Local emoji mapping file path. |

---

## MongoDB Setup & 25,000+ User Migration

Free hosting platforms (like Render Free Tier) reset local disk storage on every redeploy. Using **MongoDB Atlas (Free M0 512 MB tier)** keeps all 25,000+ users, plans, payments, and course materials permanently safe.

1. Create a free cluster on [MongoDB Atlas](https://www.mongodb.com/atlas).
2. Create a database user and allow Network Access (`0.0.0.0/0`).
3. Copy your connection string (`mongodb+srv://USER:PASS@cluster.mongodb.net/?retryWrites=true&w=majority`) and paste it into `MONGO_URI`.
4. **Migrating existing SQLite data (`backup.sqlite` / `.zip`):**
   - Start your bot with `MONGO_URI` configured.
   - Open `/admin` → tap **`📊 Dashboard`** and confirm it shows `💾 Database: MongoDB (...)`.
   - Tap **`📥 Import DB+Media`** and upload your old `.sqlite` or `.zip` backup file.
   - All users (25,000+ supported via chunked bulk writes), plans, payments, and settings will migrate straight into MongoDB in seconds.

---

## First-Time Admin Setup Checklist

After deploying, open your bot and send `/admin`. Tap **`📖 Setup Guide`** to see live status (`✅` vs `❌`) for every setting:

1. **Set UPI ID & Test QR:**
   - `/admin` → **`⚙️ Bot Settings`** → **`🏦 UPI ID`** → enter your UPI ID (e.g., `yourname@okicici`).
   - Tap **`🧪 Test UPI QR`** to receive a ₹1 test QR and verify it scans properly in GPay / PhonePe / Paytm.
2. **Set Support & Proof Channel:**
   - `/admin` → **`⚙️ Bot Settings`** → **`🆘 Support Contact`** (enter `@username` or `https://t.me/username`).
   - `/admin` → **`⚙️ Bot Settings`** → **`🏪 Proof Channel`** (enter `@channel` where verified purchase proofs are posted).
3. **Configure Force Subscribe (FSub):**
   - **Important:** First add your bot as an **Administrator** in your target channel.
   - `/admin` → **`⚙️ Bot Settings`** → **`📢 FSub Settings`** → **`📌 Set Channel`** (`@channel` or `-100...` ID).
   - If it is a private channel, also set **`🔗 Set Invite Link`**.
   - Use **`🔄 Switch Mode`** to choose between **`🔒 STRICT`**, **`🎁 OPTIONAL`**, or **`🔴 OFF`**.
4. **Load Telegram Premium Emojis:**
   - **Requirement:** The Telegram account that owns the bot in `@BotFather` must have an active **Telegram Premium** subscription (or a Fragment username on the bot).
   - `/admin` → **`✨ Premium Emojis`** → **`📦 Import Emoji Pack (1-Click)`** → paste `https://t.me/addemoji/YourPackName`.
   - Tap **`🧪 Test & Clean IDs`** to verify all emoji IDs with Telegram's API.

---

## Complete Inline Button Guide

### User Panel Buttons (`/start` & Purchase Flow)

| Button | What It Does |
| --- | --- |
| **[Plan Name]** (e.g. `Starter Notes Pack — ₹49`) | Shows any sample/demo media attached to that plan, followed by the Plan Card with price, delivery info, and payment/discount buttons. |
| **How to Buy** | Displays the purchase instructions message configured by the admin. |
| **Support** → **Contact Support** → **Open Support** | Opens a direct chat link to the admin's configured support account. |
| **Proof of Delivery** → **Join Proof Channel** | Opens the public channel showing verified delivery confirmations. |
| **Join Our Channel** *(Optional FSub on `/start`)* | Appears at the bottom of `/start` only in `OPTIONAL` mode if the user hasn't joined yet. Users can join voluntarily without being blocked. |
| **Join Channel** + **Verify Joined** *(Strict FSub)* | Shown immediately on `/start` when `STRICT` mode is active. Users must join your channel and tap **Verify Joined** before using any bot features. |
| **Join Channel (-X%)** + **Verify Joined (-X%)** *(Optional Discount)* | Shown on the Plan Card when `OPTIONAL` mode + Discount `%` > 0 is active. Joining and tapping **Verify Joined** unlocks the discounted price on the UPI QR code. |
| **Pay Now** | Generates a high-resolution UPI QR code and tap-to-copy UPI ID for the exact payable amount (including discount if unlocked). |
| **Verify Payment** | Asks the user to upload their payment screenshot (and UTR / Transaction ID if UTR is enabled) and forwards the request to admins. |
| **BACK TO HOME** | Returns cleanly to the `/start` plan list. |
| **Access Videos & PDFs (N)** *(Delivered after approval or `/mycourses`)* | Sends all uploaded course videos, PDFs, and study materials for the purchased plan. |
| **Join Channel / Group** *(Delivered after approval)* | Opens the private channel/group invite link linked to that plan. |

> **Tip for Users:** Buyers can type `/mycourses` (or `/courses`) anytime to re-open their purchased Videos, PDFs, and Channel links.

---

### Admin Panel Buttons (`/admin`)

#### 1. `📊 Dashboard`
- Displays live database backend (`MongoDB` or `SQLite`), total/free/premium users, new users today, pending/approved/rejected payment counts, total/today/weekly/monthly revenue, and best-selling plan.
- **`🔄 Refresh`**: Reloads live statistics.

#### 2. `💎 Plans`
- **`➕ Add New Plan`**: Guided 5-step plan creation (Name → Price → Link → Description → Pay Message). Putting a TG Premium emoji in the Plan Name automatically sets that emoji as the button icon.
- **`📋 View / Edit Plans`**: Lists all plans with quick buttons:
  - Tap the **Plan Name** for full details and actions.
  - **`✏️`** opens the **1-Click Field Editor** so you can edit a single field without redoing all steps:
    - **`📝 Edit Name`**: Change button text (supports TG Premium emoji icon at start or end).
    - **`💰 Edit Price`**: Update price in ₹.
    - **`⏳ Edit Validity`**: Set days (e.g., `30`, `90`, `365`) or `lifetime`.
    - **`🔗 Edit Link`**: Set or `clear` the plan's private group/channel link.
    - **`📄 Edit Description`**: Customize the Plan Card message (supports TG Premium emojis and variables like `{name}`, `{price}`, `{mrp}`, `{save}`, `{validity}`).
    - **`💳 Edit Pay Msg`**: Customize the QR payment caption (supports `{upi}`, `{price}`, `{name}`).
    - **`🎨 Button Color`**: Switch color between Red, Green, and Blue.
    - **`🔘 Toggle On/Off`**: Show or hide the plan on `/start`.
    - **`📚 Videos & PDFs`**: Upload/preview/clear course videos, PDFs, documents, photos, or audio directly inside the plan (send `/done` when finished).
    - **`👁️ Preview Card`**: Preview how the plan card looks to users.
  - **`🗑️`**: Delete the plan and its materials.
- **`🖼️ Set Plan Photo`**: Set an optional global plan photo.

#### 3. `🎨 Button Colors`
- Select any plan and change its `/start` button color between **🔴 Red (`danger`)**, **🟢 Green (`success`)**, and **🔵 Blue (`primary`)**.

#### 4. `📖 Setup Guide`
- Live configuration checklist showing which required/optional items are ready (`✅`) or missing (`❌` / `⚠️`).

#### 5. `👥 Users`
- Search any user by numeric ID or `@username`.
- Actions per user: **`💎 +30 Days`** (extend validity), **`❌ Remove`** (remove premium), **`🚫 Block` / `✅ Unblock`**.

#### 6. `💳 Payments`
- View the latest 30 payment requests and statuses.
- On live payment request messages sent to admins:
  - **`✅ Approve`**: Marks payment approved, activates user validity, sends the buyer their Channel Link + `Access Videos & PDFs` button, and posts a confirmation to `Proof Channel`.
  - **`❌ Reject`**: Prompts for a rejection reason and notifies the buyer.

#### 7. `⚙️ Bot Settings`
Shows live saved values for every setting at the top of the panel:
- **`🏦 UPI ID`**: Set your UPI ID (`yourname@bank`).
- **`🧪 Test UPI QR`**: Generates a ₹1 test QR code so you can verify scanning immediately.
- **`🆘 Support Contact`**: Set support `@username` or `https://t.me/...`.
- **`🏪 Proof Channel`**: Set `@channel` for automated purchase proof posts.
- **`🔓 Premium Fallback`**: Fallback channel/group link if a plan has no link set.
- **`📖 How to Buy`**: Edit the How to Buy message (TG Premium emojis supported).
- **`📢 FSub Settings`**:
  - **`📌 Set Channel`**: `@username` or `-100...` numeric channel ID.
  - **`🔗 Set Invite Link`**: Invite URL (useful for private channels).
  - **`🏷 Set Discount %`**: Discount offered in `OPTIONAL` mode (e.g., `10` for 10% OFF).
  - **`🔄 Switch Mode`**: Cycles **`🔒 STRICT`** (blocks bot until joined) → **`🎁 OPTIONAL`** (non-blocking + discount incentive) → **`🔴 OFF`**.
  - **`🗑️ Clear FSub`**: Removes FSub channel & invite link.
- **`🧾 UTR`**: Toggle whether users must submit a UTR/Transaction ID after sending a screenshot.
- **`🗑 AutoDel`**: Toggle 40-second auto-delete for temporary menus & demos (QR codes and approval messages are protected).
- **`📣 Auto Promo (30m)`**: Toggle automated 30-minute promo messages (keep `OFF` for 25,000+ user bots to avoid Telegram rate limits).

#### 8. `✨ Premium Emojis`
- **`📦 Import Emoji Pack (1-Click)`**: Paste `https://t.me/addemoji/PackName` to import every custom emoji and ID from a pack automatically.
- **`📤 Upload multi.txt`**: Upload a `multi.txt` document directly in Telegram chat.
- **`➕ Add / Paste Emojis`**: Send Telegram Premium emojis directly in chat (auto-extracts IDs without needing `@ShowJsonBot`) or paste `<emoji>  <custom_emoji_id>` lines.
- **`🔄 Reload Emojis`**: Reloads mappings from Database + `multi.txt` without restarting.
- **`🧪 Test & Clean IDs`**: Verifies all saved IDs against Telegram's API and offers a 1-tap **`🧹 Remove Invalid IDs`** button if any ID is invalid.
- **`🗑️ Clear All Emojis`**: Clears stored emoji mappings.

#### 9. `🖼️ Welcome Settings`
- Shows live status of Welcome Text, Image, and Video count.
- **`✏️ Welcome Text`**: Set welcome message (supports `{user}` and direct TG Premium emojis).
- **`🖼️ Welcome Image`** / **`🎥 5 Welcome Videos`**: Upload intro image or up to 5 videos (send `/done` when finished).
- **`👁️ Preview`**: Preview the `/start` screen immediately.
- **`🗑️ Remove Image`** / **`🗑️ Remove Videos`**: Remove welcome media.

#### 10. `🎬 Demo Media`
- Pick **`🌐 Global Demo (All Plans)`** or a specific plan.
- **`➕ Add Demo`**: Send sample videos, photos, GIFs, or PDFs (finish with `/done`).
- **`📋 View Demos`** / **`🗑️ Clear`**: Preview or delete uploaded demos.

#### 11. `📢 Broadcast`
- Select target audience: **`👥 All Users`**, **`💎 Premium Only`**, or **`🆓 Free Only`**.
- Send any text, photo, video, PDF/document, audio, voice, GIF, or sticker (TG Premium emojis supported).
- Preview and tap **`📤 Send Now`** (runs asynchronously with rate-limit handling).

#### 12. `🛡 Content Protection`
- Toggle `protect_content` **`🟢 ON`** / **`🔴 OFF`** (blocks forwarding, copying text, and saving media for non-admin users).

#### 13. `👑 Admin Management`
- View current admin IDs, **`➕ Add Admin`**, or **`➖ Remove Admin`**.

#### 14. `🏷 Change Bot Name` & `🖼 Change Bot Photo`
- Update your bot's display name or profile picture directly from Telegram.

#### 15. `🧬 Clone Bot`
- **`➕ Create New Clone`**: Enter a new BotFather token and the new admin's numeric User ID. The built-in clone manager validates the token, creates an isolated database (and isolated MongoDB database if `MONGO_URI` is set), copies text settings & plans safely, and launches the clone automatically.
- **`📋 Manage Clones`**: Start (`🟢`), stop (`🔴`), or delete (`🗑`) cloned bots.

#### 16. `📤 Export DB+Media`, `📥 Import DB+Media`, `💾 Backup SQLite`
- **`📤 Export DB+Media`**: Packages database (`backup.sqlite` works even on MongoDB!) + all media into a `.zip` file (auto-splits if >49 MB).
- **`📥 Import DB+Media`**: Upload a `.zip` or `.sqlite` file to restore data or migrate SQLite data into MongoDB.
- **`💾 Backup SQLite`**: Downloads a single `.sqlite` database snapshot.

---

## Troubleshooting

- **Bot does not start (`BOT_TOKEN` or `ADMIN_ID` error):** Verify both `BOT_TOKEN` and numeric `ADMIN_ID` are set in your host's Environment Variables.
- **Data resets after Render redeploy:** Set `MONGO_URI` to a MongoDB Atlas cluster so data is stored externally instead of on ephemeral local disk.
- **Premium emojis appear as normal emojis:**
  1. Ensure the bot owner account in `@BotFather` has active **Telegram Premium**.
  2. Open `/admin` → **`✨ Premium Emojis`** → **`🧪 Test & Clean IDs`** to confirm valid IDs are loaded.
- **FSub fails to verify users:** Make sure the bot is added as an **Administrator** in the FSub channel.
- **UPI QR fails to scan:** Check your UPI ID format (`name@bank`) in `/admin` → **`⚙️ Bot Settings`** → **`🏦 UPI ID`** and test it using **`🧪 Test UPI QR`**.