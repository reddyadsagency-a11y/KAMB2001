import asyncio
import atexit
import json
import logging
import os
import shutil
import subprocess
import sys
import tempfile
import urllib.parse
import zipfile
from datetime import datetime, timezone

from telegram import Bot, InlineKeyboardMarkup, InputFile
from telegram.error import RetryAfter, TelegramError

from config import ADMIN_ID, EMOJI_FILE, ENABLE_PREMIUM_EMOJI
from database import (
    add_demo_media,
    clear_demo_media,
    clones_dir,
    collect_media_refs,
    current_admin_ids,
    db_backend_name,
    delete_clone,
    esc,
    export_to_sqlite_file,
    fetch_all_plans,
    fetch_clone,
    fetch_clones,
    fetch_demos_by_scope,
    get_active_user_ids,
    get_setting,
    import_from_sqlite_file,
    is_clone_instance,
    seed_clone_db,
    set_setting,
    update_clone_status,
    update_media_file_id_everywhere,
    upsert_clone,
    using_mongo,
    validate_sqlite_file,
)
from ui_helpers import (
    admin_main_keyboard,
    answer,
    back_kb,
    btn,
    build_entities,
    clear_db_emojis,
    edit_msg,
    extract_tg_emojis,
    get_fsub_config,
    get_unique_emoji_items,
    import_emoji_pack_from_bot,
    merge_emojis,
    parse_emoji_lines,
    reload_emojis,
    remove_invalid_emojis,
    reply_msg,
    send_msg,
    send_photo_msg,
    send_start_screen,
)
from user_handlers import generate_upi_qr_bytes

logger = logging.getLogger(__name__)

_CLONE_PROCS = {}


def _short(val, limit=32):
    if not val or not str(val).strip():
        return "❌ Not Set"
    s = " ".join(str(val).split())
    return s if len(s) <= limit else s[: limit - 3] + "..."


# ==================== SAFE CLONE BOT MANAGER ====================

def _mask_token(token):
    if not token or ":" not in token:
        return "***"
    prefix, secret = token.split(":", 1)
    if len(secret) <= 8:
        return f"{prefix}:***"
    return f"{prefix}:{secret[:4]}...{secret[-4:]}"


def clone_is_running(clone_id):
    proc = _CLONE_PROCS.get(clone_id)
    return proc is not None and proc.poll() is None


def stop_clone_process(clone_id):
    proc = _CLONE_PROCS.pop(clone_id, None)
    if proc is not None and proc.poll() is None:
        try:
            proc.terminate()
            proc.wait(timeout=3)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass


def launch_clone_process(clone_row):
    cid = clone_row["id"]
    if clone_is_running(cid):
        return _CLONE_PROCS[cid], None

    bot_id = clone_row.get("bot_id") or cid
    clone_mongo_db = f"studybot_clone_{bot_id}" if using_mongo() else None
    seed_clone_db(clone_row["db_file"], clone_mongo_db=clone_mongo_db)

    log_path = os.path.join(clones_dir(), f"clone_{cid}.log")
    bot_entry = os.path.join(os.path.dirname(os.path.abspath(__file__)), "bot.py")

    env = os.environ.copy()
    env["BOT_TOKEN"] = clone_row["token"]
    env["ADMIN_ID"] = str(clone_row["admin_id"])
    env["ADMIN_IDS"] = ""
    env["DB_FILE"] = clone_row["db_file"]
    env["IS_CLONE_BOT"] = "1"
    if clone_mongo_db:
        env["CLONE_MONGO_DB"] = clone_mongo_db

    logf = open(log_path, "ab")
    try:
        proc = subprocess.Popen(
            [sys.executable, bot_entry],
            env=env,
            stdout=logf,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
    finally:
        logf.close()

    _CLONE_PROCS[cid] = proc
    return proc, log_path


@atexit.register
def cleanup_all_clones():
    for cid in list(_CLONE_PROCS.keys()):
        stop_clone_process(cid)


def boot_active_clones():
    if is_clone_instance():
        return
    rows = fetch_clones(active_only=True)
    for r in rows:
        try:
            launch_clone_process(r)
            logger.info(f"Auto-started clone #{r['id']} (@{r.get('bot_username')})")
        except Exception as e:
            logger.warning(f"Failed to start clone #{r['id']}: {e}")


# ==================== BROADCAST, BACKUP, EXPORT & IMPORT ====================

async def _send_content(bot, chat_id, content):
    ctype = content.get("type")
    file_id = content.get("file_id")
    text = content.get("text") or ""
    if ctype == "text":
        clean, ents = build_entities(text)
        await bot.send_message(chat_id, clean, entities=ents)
    elif ctype == "photo":
        clean, ents = build_entities(text)
        await bot.send_photo(chat_id, file_id, caption=clean, caption_entities=ents)
    elif ctype == "video":
        clean, ents = build_entities(text)
        await bot.send_video(chat_id, file_id, caption=clean, caption_entities=ents)
    elif ctype == "document":
        clean, ents = build_entities(text)
        await bot.send_document(chat_id, file_id, caption=clean, caption_entities=ents)
    elif ctype == "audio":
        clean, ents = build_entities(text)
        await bot.send_audio(chat_id, file_id, caption=clean, caption_entities=ents)
    elif ctype == "voice":
        await bot.send_voice(chat_id, file_id)
    elif ctype == "animation":
        clean, ents = build_entities(text)
        await bot.send_animation(chat_id, file_id, caption=clean, caption_entities=ents)
    elif ctype == "sticker":
        await bot.send_sticker(chat_id, file_id)
    else:
        await bot.send_message(chat_id, text or "")


async def _run_broadcast(bot, content, target, admin_chat):
    ids = get_active_user_ids(target=target)
    total = len(ids)
    success = 0
    failed = 0
    sem = asyncio.Semaphore(20)

    async def send_one(uid):
        nonlocal success, failed
        async with sem:
            for _ in range(3):
                try:
                    await _send_content(bot, uid, content)
                    success += 1
                    return
                except RetryAfter as e:
                    await asyncio.sleep(float(e.retry_after) + 0.5)
                except TelegramError:
                    failed += 1
                    return
            failed += 1

    await asyncio.gather(*(send_one(uid) for uid in ids))
    try:
        await send_msg(
            bot,
            admin_chat,
            f"📢 Broadcast Complete\n\n👥 Total: {total}\n✅ Success: {success}\n❌ Failed: {failed}",
        )
    except TelegramError:
        pass


async def backup_sqlite(q, context):
    await answer(q, "Creating SQLite backup...")
    tmpdir = tempfile.mkdtemp(prefix="bbackup_")
    dest = os.path.join(tmpdir, "backup.sqlite")
    try:
        export_to_sqlite_file(dest)
        with open(dest, "rb") as f:
            await context.bot.send_document(
                q.message.chat_id,
                f,
                filename="backup.sqlite",
                caption=f"💾 SQLite Backup (from {db_backend_name()})",
            )
    except Exception as e:
        logger.exception(f"backup send failed: {e}")
        await answer(q, "❌ Backup failed", True)
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


async def export_database(q, context):
    await answer(q, "Preparing export...")
    tmp = tempfile.mkdtemp(prefix="bexport_")
    try:
        db_dest = os.path.join(tmp, "backup.sqlite")
        export_to_sqlite_file(db_dest)

        media_dir = os.path.join(tmp, "media")
        os.makedirs(media_dir, exist_ok=True)
        refs = collect_media_refs()

        manifest = []
        ok = 0
        fail = 0
        seen = set()
        for kind, ref, fid, mtype in refs:
            if not fid or fid in seen:
                continue
            seen.add(fid)
            ext = {
                "photo": ".jpg",
                "video": ".mp4",
                "animation": ".mp4",
                "audio": ".mp3",
                "voice": ".ogg",
                "document": ".pdf",
                "doc": ".bin",
            }.get(mtype, ".bin")
            safe_ref = str(ref).replace(":", "_").replace("/", "_")
            fname = f"{kind}_{safe_ref}{ext}"
            path = os.path.join(media_dir, fname)
            try:
                tgfile = await context.bot.get_file(fid)
                if tgfile.file_path:
                    orig_ext = os.path.splitext(
                        urllib.parse.urlparse(tgfile.file_path).path
                    )[1]
                    if orig_ext:
                        fname = f"{kind}_{safe_ref}{orig_ext}"
                        path = os.path.join(media_dir, fname)
                await tgfile.download_to_drive(path)
                manifest.append({
                    "file_id": fid,
                    "kind": kind,
                    "ref": ref,
                    "path": os.path.join("media", fname),
                    "type": mtype,
                })
                ok += 1
            except Exception as e:
                logger.warning(f"export media failed {fid}: {e}")
                fail += 1

        with open(os.path.join(tmp, "manifest.json"), "w", encoding="utf-8") as f:
            json.dump(manifest, f)

        ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
        zip_path = os.path.join(tempfile.gettempdir(), f"export_{ts}.zip")
        with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
            for root, _dirs, files in os.walk(tmp):
                for fn in files:
                    full = os.path.join(root, fn)
                    arc = os.path.relpath(full, tmp)
                    zf.write(full, arc)

        total_size = os.path.getsize(zip_path)
        size_kb = total_size // 1024
        limit = 49 * 1024 * 1024

        if total_size <= limit:
            with open(zip_path, "rb") as f:
                await context.bot.send_document(
                    q.message.chat_id,
                    f,
                    filename=f"export_{ts}.zip",
                    caption=(
                        f"📤 Export Complete ({db_backend_name()})\n\n"
                        f"✅ Media: {ok}\n❌ Failed: {fail}\n📦 Size: {size_kb} KB"
                    ),
                )
        else:
            await send_msg(
                context.bot,
                q.message.chat_id,
                f"📦 ZIP is {size_kb} KB (>49 MB). Splitting into parts...\n"
                f"✅ Media: {ok} | ❌ Failed: {fail}",
            )
            parts = []
            part_num = 1
            with open(zip_path, "rb") as f:
                while True:
                    chunk = f.read(limit)
                    if not chunk:
                        break
                    part_path = os.path.join(
                        tempfile.gettempdir(), f"export_{ts}_part{part_num}.zip"
                    )
                    with open(part_path, "wb") as pf:
                        pf.write(chunk)
                    parts.append(part_path)
                    part_num += 1
            for idx, p in enumerate(parts, 1):
                try:
                    with open(p, "rb") as f:
                        await context.bot.send_document(
                            q.message.chat_id,
                            f,
                            filename=f"export_{ts}_part{idx}of{len(parts)}.zip",
                            caption=f"📦 Part {idx}/{len(parts)} — {os.path.getsize(p)//1024} KB",
                        )
                except TelegramError as e:
                    logger.warning(f"part {idx} send failed: {e}")
                finally:
                    try:
                        os.remove(p)
                    except OSError:
                        pass

        try:
            os.remove(zip_path)
        except OSError:
            pass
    except Exception as e:
        logger.exception(f"export failed: {e}")
        try:
            await answer(q, "❌ Export failed", True)
        except TelegramError:
            pass
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


async def _reupload_media(bot, chat_id, local_path, mtype="photo"):
    if mtype not in ("photo", "video", "audio", "animation", "document"):
        low = local_path.lower()
        if low.endswith((".mp4", ".mov", ".mkv")):
            mtype = "video"
        elif low.endswith((".jpg", ".jpeg", ".png", ".webp")):
            mtype = "photo"
        elif low.endswith((".mp3", ".m4a", ".ogg")):
            mtype = "audio"
        else:
            mtype = "document"
    with open(local_path, "rb") as f:
        if mtype == "video":
            m = await bot.send_video(chat_id, f)
            fid = m.video.file_id
        elif mtype == "audio":
            m = await bot.send_audio(chat_id, f)
            fid = m.audio.file_id
        elif mtype == "animation":
            m = await bot.send_animation(chat_id, f)
            fid = m.animation.file_id
        elif mtype == "document":
            m = await bot.send_document(chat_id, f)
            fid = m.document.file_id
        else:
            m = await bot.send_photo(chat_id, f)
            fid = m.photo[-1].file_id
        try:
            await m.delete()
        except TelegramError:
            pass
        return fid


async def import_from_zip(update, context, document):
    msg = update.message
    tmp = tempfile.mkdtemp(prefix="bimport_")
    try:
        tgfile = await context.bot.get_file(document.file_id)
        local = os.path.join(tmp, document.file_name or "import.bin")
        await tgfile.download_to_drive(local)
        if zipfile.is_zipfile(local):
            with zipfile.ZipFile(local, "r") as zf:
                zf.extractall(tmp)
            candidates = []
            for root, _dirs, files in os.walk(tmp):
                for fn in files:
                    if fn.endswith(".sqlite"):
                        candidates.append(os.path.join(root, fn))
            if not candidates:
                await reply_msg(update, "❌ No SQLite file in ZIP")
                return
            new_db = candidates[0]
        else:
            new_db = local

        ok_db, err_msg = validate_sqlite_file(new_db)
        if not ok_db:
            await reply_msg(update, f"❌ {err_msg}")
            return

        wait_msg = await reply_msg(
            update, f"⏳ Importing into {db_backend_name()}... Please wait."
        )
        import_from_sqlite_file(new_db)
        reload_emojis()

        manifest_path = os.path.join(tmp, "manifest.json")
        reup = 0
        failed = 0
        if os.path.exists(manifest_path):
            with open(manifest_path, "r", encoding="utf-8") as f:
                manifest = json.load(f)
            for item in manifest:
                old_fid = item.get("file_id")
                rel = item.get("path")
                mtype = item.get("type") or "photo"
                if not old_fid or not rel:
                    continue
                local_media = os.path.join(tmp, rel)
                if not os.path.exists(local_media):
                    failed += 1
                    continue
                try:
                    new_fid = await _reupload_media(
                        context.bot, msg.chat_id, local_media, mtype=mtype
                    )
                    update_media_file_id_everywhere(old_fid, new_fid)
                    reup += 1
                except Exception as e:
                    logger.warning(f"reupload failed {old_fid}: {e}")
                    failed += 1

        if wait_msg:
            try:
                await wait_msg.delete()
            except TelegramError:
                pass
        try:
            await msg.delete()
        except TelegramError:
            pass
        await reply_msg(
            update,
            f"✅ Import Complete into {db_backend_name()}!\n"
            f"📤 Media Re-uploaded: {reup}\n❌ Failed: {failed}",
        )
    except Exception as e:
        logger.exception(f"import failed: {e}")
        await reply_msg(update, f"❌ Import failed: {e}")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ==================== RENDER HELPERS ====================

def _settings_msg_and_kb():
    upi = get_setting("upi_id", "") or ""
    support = get_setting("support_id", "") or ""
    proof = get_setting("proof_channel", "") or ""
    prem_fb = get_setting("premium_channel", "") or ""
    fcfg = get_fsub_config()
    fsub_txt = f"{fcfg['mode'].upper()} ({fcfg['channel'] or 'No Channel'})"
    ap = "🟢 ON" if get_setting("auto_promo", "0") == "1" else "🔴 OFF"
    utr = "🟢 ON" if get_setting("require_utr", "1") == "1" else "🔴 OFF"
    adel = "🟢 ON" if get_setting("auto_delete_msgs", "0") == "1" else "🔴 OFF"

    msg = (
        "⚙️ BOT SETTINGS (LIVE STATUS)\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        f"💾 DB: {db_backend_name()}\n"
        f"🏦 UPI ID: <code>{esc(_short(upi, 35))}</code>\n"
        f"🆘 Support: {esc(_short(support, 30))}\n"
        f"🏪 Proof Channel: {esc(_short(proof, 30))}\n"
        f"🔓 Fallback Link: {esc(_short(prem_fb, 30))}\n"
        f"📢 FSub: {esc(fsub_txt)}\n"
        f"🧾 UTR: {utr} | 🗑 AutoDel: {adel} | 📣 Promo: {ap}\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        "Tap any option below to configure:"
    )
    kb = InlineKeyboardMarkup([
        [
            btn("🏦 UPI ID", "admin:set:upi_id", style="primary"),
            btn("🧪 Test UPI QR", "admin:upi:test", style="success"),
        ],
        [
            btn("🆘 Support Contact", "admin:set:support_id", style="primary"),
            btn("🏪 Proof Channel", "admin:set:proof_channel", style="primary"),
        ],
        [
            btn("🔓 Premium Fallback", "admin:set:premium_channel", style="primary"),
            btn("📖 How to Buy", "admin:set:howtobuy_msg", style="primary"),
        ],
        [btn("📢 FSub Settings (Strict / Optional / Off)", "admin:fsub", style="success")],
        [
            btn(f"🧾 UTR: {utr}", "admin:utr_toggle", style="primary"),
            btn(f"🗑 AutoDel: {adel}", "admin:autodel", style="danger"),
        ],
        [btn(f"📣 Auto Promo (30m): {ap}", "admin:autopromo_toggle", style="primary")],
        [btn("🔙 Back", "admin:menu", style="primary")],
    ])
    return msg, kb


def _fsub_status_msg_and_kb():
    cfg = get_fsub_config()
    ch = cfg["channel"] or "❌ Not Set"
    inv = cfg["invite"] or "❌ Not Set"
    mode = cfg["mode"]
    pct = cfg["discount_pct"]
    mode_lbl = {
        "strict": "🔒 STRICT (Must join on /start to use bot)",
        "optional": f"🎁 OPTIONAL ({pct:g}% OFF discount on join, no block)",
        "off": "🔴 OFF (Disabled)",
    }.get(mode, mode)
    msg = (
        "📢 FSUB CHANNEL SETTINGS\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        f"📌 Channel: <code>{esc(ch)}</code>\n"
        f"🔗 Invite Link: <code>{esc(inv)}</code>\n"
        f"🎯 Mode: {mode_lbl}\n"
        f"🏷 Optional Discount: {pct:g}%\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        "• STRICT: Bina join kiye bot use nahi hoga.\n"
        "• OPTIONAL: Bina join kiye use karega, join par discount milega.\n"
        "• Bot ko channel me Admin zaroor banayein."
    )
    kb = InlineKeyboardMarkup([
        [btn("📌 Set Channel (@user or -100id)", "admin:fsub:set_ch", style="primary")],
        [btn("🔗 Set Invite Link (optional)", "admin:fsub:set_inv", style="primary")],
        [btn(f"🏷 Set Discount % (Now: {pct:g}%)", "admin:fsub:set_disc", style="primary")],
        [btn("🔄 Switch Mode (Strict / Optional / Off)", "admin:fsub:mode", style="success")],
        [btn("🗑️ Clear FSub", "admin:fsub:clear", style="danger")],
        [btn("🔙 Back", "admin:settings", style="primary")],
    ])
    return msg, kb


def _emoji_panel_msg_and_kb():
    items = get_unique_emoji_items()
    enabled_txt = "🟢 ON" if ENABLE_PREMIUM_EMOJI else "🔴 OFF (Check config.py)"
    pack_name = get_setting("emoji_pack_name", "") or "Not Imported"
    sample = " ".join(k for k, _ in items[:15]) if items else "None loaded"
    msg = (
        "✨ PREMIUM EMOJI MANAGER\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        f"📦 Linked Pack: <code>{esc(pack_name)}</code>\n"
        f"📄 Sync: <code>{esc(EMOJI_FILE)}</code> + DB\n"
        f"⚡ Feature: {enabled_txt}\n"
        f"🔢 Loaded Emojis: {len(items)}\n"
        f"🎨 Sample: {sample}\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        "• Pack link (`t.me/addemoji/...`) paste karke 1 click me poora pack import karo!\n"
        "• Ya seedha TG Premium emojis bhejo / multi.txt upload karo."
    )
    kb = InlineKeyboardMarkup([
        [btn("📦 Import Emoji Pack (1-Click)", "admin:emojis:pack", style="success")],
        [btn("📤 Upload multi.txt", "admin:emojis:upload", style="primary"), btn("➕ Add / Paste Emojis", "admin:emojis:add", style="primary")],
        [btn("🔄 Reload Emojis", "admin:emojis:reload", style="primary"), btn("🧪 Test & Clean IDs", "admin:emojis:test", style="primary")],
        [btn("🗑️ Clear All Emojis", "admin:emojis:clear", style="danger")],
        [btn("🔙 Back", "admin:menu", style="primary")],
    ])
    return msg, kb


def _welcome_panel_msg_and_kb():
    wtext = get_setting("welcome_text", "") or ""
    wimg = "✅ Set" if (get_setting("welcome_image", "") or "") else "❌ None"
    wv_raw = get_setting("welcome_videos", "") or ""
    try:
        wv_cnt = len([x for x in json.loads(wv_raw) if x]) if wv_raw else 0
    except Exception:
        wv_cnt = 0
    msg = (
        "🖼️ WELCOME SETTINGS (LIVE STATUS)\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        f"📝 Welcome Text: {esc(_short(wtext, 60))}\n"
        f"🖼️ Image: {wimg}\n"
        f"🎥 Videos: {wv_cnt}/5\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        "Tap below to edit:"
    )
    kb = InlineKeyboardMarkup([
        [btn("✏️ Welcome Text", "admin:welcome:text", style="primary")],
        [btn("🖼️ Welcome Image", "admin:welcome:image", style="primary")],
        [btn("🎥 5 Welcome Videos", "admin:welcome:videos", style="primary")],
        [btn("👁️ Preview", "admin:welcome:preview", style="success")],
        [
            btn("🗑️ Remove Image", "admin:welcome:rm_image", style="danger"),
            btn("🗑️ Remove Videos", "admin:welcome:rm_videos", style="danger"),
        ],
        [btn("🔙 Back", "admin:menu", style="primary")],
    ])
    return msg, kb


def _setup_guide_msg():
    upi = get_setting("upi_id", "") or ""
    sup = get_setting("support_id", "") or ""
    proof = get_setting("proof_channel", "") or ""
    fcfg = get_fsub_config()
    em_cnt = len(get_unique_emoji_items())
    pl_cnt = len(fetch_all_plans())

    return (
        "📖 ADMIN SETUP GUIDE (LIVE CHECKLIST)\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        f"1. 💾 Database: ✅ {db_backend_name()}\n"
        f"2. 🏦 UPI ID: {'✅ ' + esc(upi) if upi else '❌ Missing → Bot Settings → UPI ID'}\n"
        f"3. 🆘 Support: {'✅ ' + esc(sup) if sup else '❌ Missing → Bot Settings → Support'}\n"
        f"4. 🏪 Proof Channel: {'✅ ' + esc(proof) if proof else '⚠️ Optional → Bot Settings → Proof Channel'}\n"
        f"5. 📢 FSub Channel: {'✅ ' + fcfg['mode'].upper() + ' (' + esc(fcfg['channel']) + ')' if fcfg['channel'] else '⚠️ Optional → Bot Settings → FSub'}\n"
        f"6. ✨ Premium Emojis: {'✅ ' + str(em_cnt) + ' loaded' if em_cnt else '⚠️ 0 loaded → Premium Emojis → Import Pack'}\n"
        f"7. 💎 Plans: ✅ {pl_cnt} plans\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        "📌 Tips:\n"
        "• Plan edit karne ke liye: Plans → View → ✏️ Edit Fields (ek-ek field alag se edit karein).\n"
        "• Render par data safe rakhne ke liye `MONGO_URI` env var set karein aur apni purani `backup.sqlite` ko `📥 Import DB+Media` se upload kar dein."
    )


async def _render_clone_list(q):
    rows = fetch_clones(active_only=False)
    kb_rows = []
    for r in rows:
        run = clone_is_running(r["id"])
        st_icon = "🟢" if run else "🔴"
        uname = f"@{r['bot_username']}" if r.get("bot_username") else f"Clone #{r['id']}"
        kb_rows.append([
            btn(f"{st_icon} {uname} (Admin: {r['admin_id']})", f"admin:clone:toggle:{r['id']}", style="primary"),
            btn("🗑", f"admin:clone:delete:{r['id']}", style="danger", auto_icon=False),
        ])
    if not rows:
        kb_rows.append([btn("➕ Create New Clone", "admin:clone:new", style="success")])
    kb_rows.append([btn("🔙 Back", "admin:clone_bot", style="primary")])
    await edit_msg(
        q,
        "📋 Cloned Bots\nTap a bot to Start/Stop, or 🗑 to Delete:",
        reply_markup=InlineKeyboardMarkup(kb_rows),
    )


# ==================== CALLBACK HANDLER ====================

async def handle_admin_tools_callback(q, context, data):
    if data == "admin:menu":
        await answer(q)
        try:
            await edit_msg(
                q,
                "👑 Admin Panel\nChoose an option below:",
                reply_markup=admin_main_keyboard(),
            )
        except TelegramError:
            await send_msg(
                context.bot,
                q.message.chat_id,
                "👑 Admin Panel\nChoose an option below:",
                reply_markup=admin_main_keyboard(),
            )
        return True

    if data == "admin:guide":
        await answer(q)
        await edit_msg(q, _setup_guide_msg(), reply_markup=back_kb("admin:menu"))
        return True

    if data == "admin:settings":
        await answer(q)
        msg, kb = _settings_msg_and_kb()
        await edit_msg(q, msg, reply_markup=kb)
        return True

    if data == "admin:upi:test":
        upi = (get_setting("upi_id", "") or "").strip()
        if not upi or "@" not in upi:
            await answer(q, "⚠️ Pehle sahi UPI ID set karein (e.g. name@bank)", True)
            return True
        await answer(q, "Generating test QR...")
        try:
            qr, upi_url = generate_upi_qr_bytes(upi, 1, merchant_name="StudyStore")
            await send_photo_msg(
                context.bot,
                q.message.chat_id,
                qr,
                f"🧪 TEST UPI QR (₹1)\n━━━━━━━━━━━━━━━━━━━━\n🏦 UPI: <code>{esc(upi)}</code>\n🔗 URI: <code>{esc(upi_url)}</code>\n\nIsko GPay / PhonePe / Paytm se scan karke check karein!",
                reply_markup=back_kb("admin:settings"),
                force_protect=False,
            )
        except Exception as e:
            await reply_msg(q, f"❌ QR Error: {e}")
        return True

    if data == "admin:autopromo_toggle":
        await answer(q)
        cur = get_setting("auto_promo", "0") or "0"
        nxt = "0" if cur == "1" else "1"
        set_setting("auto_promo", nxt)
        msg, kb = _settings_msg_and_kb()
        await edit_msg(q, msg, reply_markup=kb)
        return True

    if data == "admin:emojis":
        await answer(q)
        msg, kb = _emoji_panel_msg_and_kb()
        await edit_msg(q, msg, reply_markup=kb)
        return True

    if data == "admin:emojis:pack":
        await answer(q)
        context.user_data["_manual_state"] = "emoji_import_pack"
        await edit_msg(
            q,
            "📦 1-CLICK EMOJI PACK IMPORT\n"
            "━━━━━━━━━━━━━━━━━━━━\n"
            "Apne Telegram Custom Emoji Pack ka link ya naam bhejein:\n"
            "Example: <code>https://t.me/addemoji/PackName</code>\n\n"
            "Bot us pack ke saare emojis aur unki exact IDs automatically import kar lega!",
            reply_markup=back_kb("admin:emojis"),
        )
        return True

    if data == "admin:emojis:upload":
        await answer(q)
        context.user_data["_manual_state"] = "emoji_upload_file"
        await edit_msg(
            q,
            "📤 Send your multi.txt file as a Document right here.\n\n"
            "Format inside file:\n<code>💎  5368324170671202286</code>\n<code>💳  5402549639771596623</code>",
            reply_markup=back_kb("admin:emojis"),
        )
        return True

    if data == "admin:emojis:add":
        await answer(q)
        context.user_data["_manual_state"] = "emoji_add_text"
        await edit_msg(
            q,
            "➕ Send Emojis to Add:\n\n"
            "1️⃣ Seedha TG Premium emojis bhej do (e.g. 🔥 💎 👑 💳 ✅) — bot khud ID nikaal lega!\n"
            "2️⃣ YA lines paste karo:\n<code>💳  5402549639771596623</code>",
            reply_markup=back_kb("admin:emojis"),
        )
        return True

    if data == "admin:emojis:reload":
        cnt = reload_emojis()
        await answer(q, f"🔄 Reloaded {cnt} emojis!", True)
        msg, kb = _emoji_panel_msg_and_kb()
        await edit_msg(q, msg, reply_markup=kb)
        return True

    if data == "admin:emojis:clear":
        clear_db_emojis()
        set_setting("emoji_pack_name", "")
        await answer(q, "🗑️ All emojis cleared", True)
        msg, kb = _emoji_panel_msg_and_kb()
        await edit_msg(q, msg, reply_markup=kb)
        return True

    if data == "admin:emojis:test":
        await answer(q, "Testing emoji IDs...")
        items = get_unique_emoji_items()
        if not items:
            await send_msg(
                context.bot,
                q.message.chat_id,
                "⚠️ No emojis loaded yet! Pack import karo ya multi.txt upload karo.",
                reply_markup=back_kb("admin:emojis"),
            )
            return True
        ids = [cid for _, cid in items]
        valid_ids = set()
        try:
            for i in range(0, len(ids), 200):
                chunk = ids[i : i + 200]
                stickers = await context.bot.get_custom_emoji_stickers(
                    custom_emoji_ids=chunk
                )
                for st in stickers:
                    if getattr(st, "custom_emoji_id", None):
                        valid_ids.add(str(st.custom_emoji_id))
        except TelegramError as e:
            await send_msg(
                context.bot,
                q.message.chat_id,
                f"❌ Telegram API Test Error: {esc(e)}",
                reply_markup=back_kb("admin:emojis"),
            )
            return True

        bad = [(em, cid) for em, cid in items if cid not in valid_ids]
        if not bad:
            sample_preview = " ".join(em for em, _ in items[:25])
            await send_msg(
                context.bot,
                q.message.chat_id,
                f"✅ All {len(items)} emoji IDs are VALID!\n\nPreview: {sample_preview}",
                reply_markup=back_kb("admin:emojis"),
            )
        else:
            context.user_data["bad_emoji_ids"] = [cid for _, cid in bad]
            bad_lines = "\n".join(
                f"• {em} -> <code>{cid}</code>" for em, cid in bad[:20]
            )
            kb = InlineKeyboardMarkup([
                [btn(f"🧹 Remove {len(bad)} Invalid IDs", "admin:emojis:clean_bad", style="danger")],
                [btn("🔙 Back", "admin:emojis", style="primary")],
            ])
            await send_msg(
                context.bot,
                q.message.chat_id,
                f"⚠️ Found {len(bad)} INVALID emoji IDs:\n\n{bad_lines}\n\nRemove karne ke liye niche button dabao:",
                reply_markup=kb,
            )
        return True

    if data == "admin:emojis:clean_bad":
        bad_ids = context.user_data.pop("bad_emoji_ids", []) or []
        cnt = remove_invalid_emojis(bad_ids)
        await answer(q, f"🧹 Cleaned! {cnt} valid emojis left.", True)
        msg, kb = _emoji_panel_msg_and_kb()
        await edit_msg(q, msg, reply_markup=kb)
        return True

    if data == "admin:fsub":
        await answer(q)
        msg, kb = _fsub_status_msg_and_kb()
        await edit_msg(q, msg, reply_markup=kb)
        return True

    if data == "admin:fsub:set_ch":
        await answer(q)
        context.user_data["_manual_state"] = "set_fsub_channel"
        await edit_msg(
            q,
            "📌 Send Channel @username (e.g. @mychannel) or Channel ID (e.g. -1001234567890):",
            reply_markup=back_kb("admin:fsub"),
        )
        return True

    if data == "admin:fsub:set_inv":
        await answer(q)
        context.user_data["_manual_state"] = "set_fsub_invite"
        await edit_msg(
            q,
            "🔗 Send Channel Invite Link (https://t.me/+... or @username) — ya 'skip' bhejein:",
            reply_markup=back_kb("admin:fsub"),
        )
        return True

    if data == "admin:fsub:set_disc":
        await answer(q)
        context.user_data["_manual_state"] = "set_fsub_discount"
        await edit_msg(
            q,
            "🏷 Send Discount % for Optional FSub (e.g. 10, 15, 20 — 0 to disable):",
            reply_markup=back_kb("admin:fsub"),
        )
        return True

    if data == "admin:fsub:mode":
        await answer(q)
        cur = (get_setting("fsub_mode", "strict") or "strict").lower()
        nxt = {"strict": "optional", "optional": "off", "off": "strict"}.get(
            cur, "strict"
        )
        set_setting("fsub_mode", nxt)
        msg, kb = _fsub_status_msg_and_kb()
        await edit_msg(q, msg, reply_markup=kb)
        return True

    if data == "admin:fsub:clear":
        await answer(q)
        set_setting("fsub_channel", "")
        set_setting("fsub_invite", "")
        await answer(q, "✅ FSub cleared", True)
        msg, kb = _fsub_status_msg_and_kb()
        await edit_msg(q, msg, reply_markup=kb)
        return True

    if data.startswith("admin:set:"):
        await answer(q)
        key = data.split(":", 2)[2]
        cur_val = get_setting(key, "") or "Not Set"
        context.user_data["_manual_state"] = f"set:{key}"
        await edit_msg(
            q,
            f"📝 Current `{key}`:\n<code>{esc(_short(cur_val, 150))}</code>\n\nSend new value:",
            reply_markup=back_kb("admin:settings"),
        )
        return True

    if data == "admin:welcome":
        await answer(q)
        msg, kb = _welcome_panel_msg_and_kb()
        await edit_msg(q, msg, reply_markup=kb)
        return True

    if data == "admin:welcome:text":
        await answer(q)
        cur = get_setting("welcome_text", "") or ""
        context.user_data["_manual_state"] = "set:welcome_text"
        await edit_msg(
            q,
            f"📝 Current Welcome Text:\n{_short(cur, 200)}\n\nSend new welcome text (TG Premium emojis supported):",
            reply_markup=back_kb("admin:welcome"),
        )
        return True

    if data == "admin:welcome:image":
        await answer(q)
        context.user_data["_manual_state"] = "welcome_image"
        await edit_msg(
            q, "🖼️ Send welcome image:", reply_markup=back_kb("admin:welcome")
        )
        return True

    if data == "admin:welcome:videos":
        await answer(q)
        context.user_data["_manual_state"] = "welcome_videos"
        context.user_data["wv_tmp"] = []
        await edit_msg(
            q,
            "🎥 Send up to 5 videos one by one. Send /done to finish.",
            reply_markup=back_kb("admin:welcome"),
        )
        return True

    if data == "admin:welcome:preview":
        await answer(q, "Sending preview...")
        await send_start_screen(context.bot, q.message.chat_id, skip_fsub=True)
        return True

    if data == "admin:welcome:rm_image":
        set_setting("welcome_image", "")
        await answer(q, "✅ Image removed", True)
        msg, kb = _welcome_panel_msg_and_kb()
        await edit_msg(q, msg, reply_markup=kb)
        return True

    if data == "admin:welcome:rm_videos":
        set_setting("welcome_videos", "")
        await answer(q, "✅ Videos removed", True)
        msg, kb = _welcome_panel_msg_and_kb()
        await edit_msg(q, msg, reply_markup=kb)
        return True

    if data == "admin:demo":
        await answer(q)
        plans = fetch_all_plans()
        rows = [[btn("🌐 Global Demo (All Plans)", "admin:demo:plan:0", style="primary")]]
        for p in plans:
            rows.append([btn(f"💎 {p['name']}", f"admin:demo:plan:{p['id']}", style="success")])
        rows.append([btn("🗑️ Clear ALL Demos", "admin:demo:clear", style="danger")])
        rows.append([btn("🔙 Back", "admin:menu", style="primary")])
        await edit_msg(
            q,
            "🎬 Demo Videos & PDFs\n\nPehle plan select karo:",
            reply_markup=InlineKeyboardMarkup(rows),
        )
        return True

    if data.startswith("admin:demo:plan:"):
        await answer(q)
        pid = int(data.rsplit(":", 1)[1])
        context.user_data["demo_plan_id"] = pid
        title = "🌐 Global Demo" if pid == 0 else f"💎 Plan #{pid} Demo"
        cnt = len(fetch_demos_by_scope(pid))
        rows = [
            [btn("➕ Add Demo", "admin:demo:add", style="success")],
            [btn(f"📋 View Demos ({cnt})", "admin:demo:view", style="primary")],
            [btn("🗑️ Clear This Plan's Demos", "admin:demo:clear_plan", style="danger")],
            [btn("🔙 Back", "admin:demo", style="primary")],
        ]
        await edit_msg(
            q,
            f"🎬 {title} ({cnt} files)\n\nAdd/View/Clear:",
            reply_markup=InlineKeyboardMarkup(rows),
        )
        return True

    if data == "admin:demo:add":
        await answer(q)
        context.user_data["_manual_state"] = "demo_add"
        context.user_data["demo_count"] = 0
        await edit_msg(
            q,
            "📤 Send demo media — video, photo, GIF, or PDF/document.\n"
            "✅ Mix allowed — send any type.\n\nSend /done to finish.",
            reply_markup=back_kb("admin:demo"),
        )
        return True

    if data == "admin:demo:view":
        await answer(q)
        pid = context.user_data.get("demo_plan_id", 0)
        rows = fetch_demos_by_scope(pid)
        if not rows:
            await answer(q, "No demos", True)
            return True
        for r in rows:
            try:
                if r["media_type"] == "video":
                    await context.bot.send_video(q.message.chat_id, r["file_id"])
                elif r["media_type"] == "photo":
                    await context.bot.send_photo(q.message.chat_id, r["file_id"])
                elif r["media_type"] == "animation":
                    await context.bot.send_animation(q.message.chat_id, r["file_id"])
                else:
                    await context.bot.send_document(q.message.chat_id, r["file_id"])
            except TelegramError as e:
                logger.warning(f"demo send failed: {e}")
        return True

    if data == "admin:demo:clear_plan":
        pid = context.user_data.get("demo_plan_id", 0)
        clear_demo_media(pid_or_zero=pid, clear_all=False)
        await answer(q, "✅ Cleared", True)
        return True

    if data == "admin:demo:clear":
        clear_demo_media(clear_all=True)
        await answer(q, "✅ Cleared", True)
        return True

    if data == "admin:broadcast":
        await answer(q)
        rows = [
            [btn("👥 All Users", "admin:broadcast:target:all", style="primary")],
            [btn("💎 Premium Only", "admin:broadcast:target:premium", style="success")],
            [btn("🆓 Free Only", "admin:broadcast:target:free", style="primary")],
            [btn("🔙 Back", "admin:menu", style="primary")],
        ]
        await edit_msg(
            q,
            "📢 Broadcast\nChoose target audience:",
            reply_markup=InlineKeyboardMarkup(rows),
        )
        return True

    if data.startswith("admin:broadcast:target:"):
        await answer(q)
        target = data.rsplit(":", 1)[1]
        context.user_data["bc_target"] = target
        context.user_data["_manual_state"] = "broadcast_content"
        await edit_msg(
            q,
            f"📢 Send broadcast content (target: {target}, TG Premium emojis supported):",
            reply_markup=back_kb("admin:broadcast"),
        )
        return True

    if data == "admin:broadcast:send":
        await answer(q)
        content = context.user_data.get("bc_content")
        target = context.user_data.get("bc_target", "all")
        if not content:
            await answer(q, "❌ No content", True)
            return True
        await answer(q, "📢 Broadcast started in background", True)
        asyncio.create_task(
            _run_broadcast(context.bot, content, target, q.message.chat_id)
        )
        context.user_data.pop("bc_content", None)
        context.user_data.pop("_manual_state", None)
        return True

    if data == "admin:broadcast:cancel":
        await answer(q)
        context.user_data.pop("bc_content", None)
        context.user_data.pop("_manual_state", None)
        await edit_msg(
            q, "❌ Broadcast cancelled", reply_markup=back_kb("admin:broadcast")
        )
        return True

    if data == "admin:utr_toggle":
        await answer(q)
        cur = get_setting("require_utr", "1") or "1"
        new_val = "0" if cur == "1" else "1"
        set_setting("require_utr", new_val)
        msg, kb = _settings_msg_and_kb()
        await edit_msg(q, msg, reply_markup=kb)
        return True

    if data == "admin:autodel":
        await answer(q)
        cur = get_setting("auto_delete_msgs", "0") or "0"
        new_val = "0" if cur == "1" else "1"
        set_setting("auto_delete_msgs", new_val)
        msg, kb = _settings_msg_and_kb()
        await edit_msg(q, msg, reply_markup=kb)
        return True

    if data == "admin:protect":
        await answer(q)
        cur = get_setting("protect_content", "0")
        new_val = "0" if cur == "1" else "1"
        set_setting("protect_content", new_val)
        status = "🟢 ON" if new_val == "1" else "🔴 OFF"
        kb = InlineKeyboardMarkup([
            [btn(f"🛡 Content Protection: {status}", "admin:protect", style="primary")],
            [btn("🔙 Back", "admin:menu", style="primary")],
        ])
        info = (
            "🛡 CONTENT PROTECTION\n"
            "━━━━━━━━━━━━━━━━━━━━\n"
            f"Status: {status}\n\n"
            "When ON: No forwarding, No copy text, No save media.\n"
            "Tap button to toggle."
        )
        await edit_msg(q, info, reply_markup=kb)
        return True

    if data == "admin:change_name":
        await answer(q)
        cur = get_setting("bot_name", "") or "Default"
        context.user_data["_manual_state"] = "bot_name"
        await edit_msg(
            q,
            f"🏷 Current Name: {esc(cur)}\n\nSend new Bot Name:",
            reply_markup=back_kb("admin:menu"),
        )
        return True

    if data == "admin:change_photo":
        await answer(q)
        context.user_data["_manual_state"] = "bot_photo"
        await edit_msg(
            q,
            "🖼 Send new Bot Profile Photo:",
            reply_markup=back_kb("admin:menu"),
        )
        return True

    if data == "admin:clone_bot":
        await answer(q)
        if is_clone_instance():
            await edit_msg(
                q,
                "⚠️ Clone bot ke andar se sub-clone nahi banaya ja sakta.",
                reply_markup=back_kb("admin:menu"),
            )
            return True
        all_clones = fetch_clones(active_only=False)
        cnt = len(all_clones)
        running_cnt = sum(1 for cid in _CLONE_PROCS if clone_is_running(cid))
        kb = InlineKeyboardMarkup([
            [btn("➕ Create New Clone", "admin:clone:new", style="success")],
            [btn(f"📋 Manage Clones ({running_cnt}/{cnt} running)", "admin:clone:list", style="primary")],
            [btn("🔙 Back", "admin:menu", style="primary")],
        ])
        await edit_msg(
            q,
            "🧬 CLONE BOT MANAGER\n"
            "━━━━━━━━━━━━━━━━━━━━\n"
            f"💾 Mode: {db_backend_name()}\n"
            f"📦 Total Clones: {cnt}\n"
            f"🟢 Currently Running: {running_cnt}\n"
            "━━━━━━━━━━━━━━━━━━━━\n"
            "Har clone ka alag database hota hai aur text/plans safely copy hote hain.",
            reply_markup=kb,
        )
        return True

    if data == "admin:clone:new":
        await answer(q)
        if is_clone_instance():
            await answer(q, "Not allowed on clone", True)
            return True
        context.user_data["_manual_state"] = "clone_token"
        await edit_msg(
            q,
            "🧬 Step 1/2 — Send NEW Bot Token from @BotFather:",
            reply_markup=back_kb("admin:clone_bot"),
        )
        return True

    if data == "admin:clone:list":
        await answer(q)
        await _render_clone_list(q)
        return True

    if data.startswith("admin:clone:toggle:"):
        await answer(q)
        cid = int(data.rsplit(":", 1)[1])
        row = fetch_clone(cid)
        if row is None:
            await answer(q, "Clone not found", True)
            return True
        if clone_is_running(cid):
            stop_clone_process(cid)
            update_clone_status(cid, "stopped")
            await answer(q, "🔴 Clone stopped", True)
        else:
            try:
                proc, _ = launch_clone_process(row)
                await asyncio.sleep(1.0)
                if proc.poll() is not None:
                    await answer(q, "❌ Clone failed to start (check token)", True)
                else:
                    update_clone_status(cid, "active")
                    await answer(q, "🟢 Clone started", True)
            except Exception as e:
                await answer(q, f"❌ Error: {e}", True)
        await _render_clone_list(q)
        return True

    if data.startswith("admin:clone:delete:"):
        await answer(q)
        cid = int(data.rsplit(":", 1)[1])
        row = delete_clone(cid)
        stop_clone_process(cid)
        if row and row.get("db_file") and os.path.exists(row["db_file"]):
            try:
                os.remove(row["db_file"])
            except OSError:
                pass
        await answer(q, "🗑️ Clone deleted", True)
        await edit_msg(q, "✅ Clone removed.", reply_markup=back_kb("admin:clone:list"))
        return True

    if data == "admin:security":
        await answer(q)
        ids = sorted(current_admin_ids())
        txt = "👑 Admin Management\n━━━━━━━━━━━━━━━━━━━━\n" + "\n".join(
            f"🆔 <code>{i}</code>" for i in ids
        )
        rows = [
            [btn("➕ Add Admin", "admin:security:add", style="success")],
            [btn("➖ Remove Admin", "admin:security:remove", style="danger")],
            [btn("🔙 Back", "admin:menu", style="primary")],
        ]
        await edit_msg(q, txt, reply_markup=InlineKeyboardMarkup(rows))
        return True

    if data == "admin:security:add":
        await answer(q)
        context.user_data["_manual_state"] = "admin_add"
        await edit_msg(
            q, "➕ Send user ID to add as admin:", reply_markup=back_kb("admin:security")
        )
        return True

    if data == "admin:security:remove":
        await answer(q)
        context.user_data["_manual_state"] = "admin_remove"
        await edit_msg(
            q,
            "➖ Send user ID to remove from admins:",
            reply_markup=back_kb("admin:security"),
        )
        return True

    if data == "admin:db:export":
        await export_database(q, context)
        return True

    if data == "admin:db:import":
        await answer(q)
        context.user_data["_manual_state"] = "db_import"
        await edit_msg(
            q,
            f"📥 Send ZIP or `.sqlite` backup file to import into **{db_backend_name()}**:",
            reply_markup=back_kb("admin:menu"),
        )
        return True

    if data == "admin:db:backup":
        await backup_sqlite(q, context)
        return True

    return False


# ==================== TEXT/MEDIA STATE HANDLER ====================

async def handle_admin_tools_state(update, context, state):
    msg = update.message
    text = (msg.text or "").strip()

    if state == "emoji_import_pack":
        if not text:
            await reply_msg(update, "❌ Pack link ya pack name bhejein (e.g. https://t.me/addemoji/PackName)")
            return True
        wait_m = await reply_msg(update, "⏳ Importing emoji pack...")
        try:
            added, total, title = await import_emoji_pack_from_bot(context.bot, text)
            if wait_m:
                try:
                    await wait_m.delete()
                except TelegramError:
                    pass
            if added == 0:
                await reply_msg(
                    update,
                    f"⚠️ {title}",
                    reply_markup=back_kb("admin:emojis"),
                )
                return True
            context.user_data.pop("_manual_state", None)
            await reply_msg(
                update,
                f"✅ Pack Imported: {title}\n📥 Imported: {added} emojis\n🔢 Total Active: {total}",
                reply_markup=back_kb("admin:emojis"),
            )
        except Exception as e:
            await reply_msg(
                update,
                f"❌ Import Failed: {e}\nMake sure it is a valid Custom Emoji Pack link.",
                reply_markup=back_kb("admin:emojis"),
            )
        return True

    if state == "emoji_upload_file":
        if not msg.document:
            await reply_msg(update, "❌ Please send your multi.txt file as a Document.")
            return True
        if msg.document.file_size and msg.document.file_size > 1024 * 1024:
            await reply_msg(update, "❌ File too large (max 1 MB).")
            return True
        try:
            tg_file = await context.bot.get_file(msg.document.file_id)
            raw_bytes = bytes(await tg_file.download_as_bytearray())
            raw_text = raw_bytes.decode("utf-8", errors="ignore")
            pairs = parse_emoji_lines(raw_text)
            if not pairs:
                await reply_msg(
                    update,
                    "❌ File me koi valid `<emoji>  <custom_emoji_id>` line nahi mili.",
                    reply_markup=back_kb("admin:emojis"),
                )
                return True
            total = merge_emojis(pairs, replace_all=False)
            context.user_data.pop("_manual_state", None)
            await reply_msg(
                update,
                f"✅ Uploaded & Saved!\n📥 Added: {len(pairs)}\n🔢 Total Active: {total}",
                reply_markup=back_kb("admin:emojis"),
            )
        except Exception as e:
            await reply_msg(update, f"❌ Failed to read file: {e}")
        return True

    if state == "emoji_add_text":
        if not text:
            await reply_msg(update, "❌ Please send TG Premium emojis or `emoji  id` lines.")
            return True
        _, direct_pairs = extract_tg_emojis(msg.text or "", msg.entities)
        text_pairs = parse_emoji_lines(text)
        all_pairs = list(text_pairs) + list(direct_pairs)
        if not all_pairs:
            await reply_msg(
                update,
                "❌ Koi valid TG Premium emoji ya `emoji  ID` line nahi mili.",
                reply_markup=back_kb("admin:emojis"),
            )
            return True
        total = merge_emojis(all_pairs, replace_all=False)
        context.user_data.pop("_manual_state", None)
        preview = " ".join(em for em, _ in all_pairs[:15])
        await reply_msg(
            update,
            f"✅ Saved {len(all_pairs)} emojis!\n🎨 Added: {preview}\n🔢 Total Active: {total}",
            reply_markup=back_kb("admin:emojis"),
        )
        return True

    if state == "set_fsub_channel":
        val = text.strip()
        if val.startswith(("https://t.me/", "http://t.me/", "t.me/")):
            slug = val.rstrip("/").split("/")[-1]
            if slug.startswith("+"):
                set_setting(
                    "fsub_invite", val if val.startswith("http") else "https://" + val
                )
                set_setting("fsub_channel", val)
            else:
                set_setting("fsub_channel", "@" + slug.lstrip("@"))
        else:
            set_setting("fsub_channel", val)
        context.user_data.pop("_manual_state", None)
        await reply_msg(
            update, f"✅ FSub channel saved: {val}", reply_markup=back_kb("admin:fsub")
        )
        return True

    if state == "set_fsub_invite":
        val = "" if text.lower() == "skip" else text.strip()
        set_setting("fsub_invite", val)
        context.user_data.pop("_manual_state", None)
        await reply_msg(
            update, "✅ FSub invite link saved!", reply_markup=back_kb("admin:fsub")
        )
        return True

    if state == "set_fsub_discount":
        try:
            pct = float(text)
            if pct < 0 or pct > 90:
                await reply_msg(update, "❌ Send a number between 0 and 90")
                return True
        except ValueError:
            await reply_msg(update, "❌ Send a valid number (e.g. 10)")
            return True
        set_setting("fsub_discount_pct", f"{pct:g}")
        context.user_data.pop("_manual_state", None)
        await reply_msg(
            update,
            f"✅ FSub Discount set to {pct:g}%",
            reply_markup=back_kb("admin:fsub"),
        )
        return True

    if state.startswith("set:"):
        key = state.split(":", 1)[1]
        if key in ("welcome_text", "howtobuy_msg"):
            val, pairs = extract_tg_emojis(msg.text or "", msg.entities)
            if pairs:
                merge_emojis(pairs, replace_all=False)
            set_setting(key, val)
        else:
            set_setting(key, text)
        context.user_data.pop("_manual_state", None)
        back_target = "admin:welcome" if key == "welcome_text" else "admin:settings"
        await reply_msg(update, f"✅ Saved {key}", reply_markup=back_kb(back_target))
        return True

    if state == "clone_token":
        token = text.strip()
        if ":" not in token or not token.split(":", 1)[0].isdigit():
            await reply_msg(update, "❌ Invalid Token format. @BotFather se sahi token bhejein.")
            return True
        try:
            async with Bot(token) as tb:
                clone_me = await tb.get_me()
            main_me = await context.bot.get_me()
            if clone_me.id == main_me.id:
                await reply_msg(
                    update, "❌ Yeh current bot ka hi token hai! Naya bot token bhejein."
                )
                return True
        except Exception as e:
            await reply_msg(update, f"❌ Invalid ya expired bot token: {e}")
            return True

        context.user_data["clone_token"] = token
        context.user_data["clone_bot_id"] = clone_me.id
        context.user_data["clone_bot_username"] = clone_me.username or ""
        context.user_data["clone_bot_name"] = clone_me.first_name or "Clone Bot"
        context.user_data["_manual_state"] = "clone_admin"
        await reply_msg(
            update,
            f"✅ Verified @{clone_me.username} ({clone_me.first_name})\n\n"
            "🧬 Step 2/2 — Send NEW Admin User ID (numeric):",
        )
        return True

    if state == "clone_admin":
        admin_raw = text.strip()
        if not admin_raw.isdigit() or int(admin_raw) <= 0:
            await reply_msg(update, "❌ Invalid numeric User ID.")
            return True
        token = context.user_data.get("clone_token")
        bot_id = context.user_data.get("clone_bot_id") or 0
        bot_username = context.user_data.get("clone_bot_username") or ""
        bot_name = context.user_data.get("clone_bot_name") or "Clone Bot"
        admin_id = int(admin_raw)
        if not token:
            context.user_data.pop("_manual_state", None)
            await reply_msg(update, "❌ Token session expired. Dobara try karein.")
            return True

        db_path = os.path.join(clones_dir(), f"clone_{bot_id}.sqlite")
        clone_row = upsert_clone(
            bot_id=bot_id,
            bot_username=bot_username,
            bot_name=bot_name,
            token=token,
            admin_id=admin_id,
            db_file=db_path,
        )

        for k in (
            "_manual_state",
            "clone_token",
            "clone_bot_id",
            "clone_bot_username",
            "clone_bot_name",
        ):
            context.user_data.pop(k, None)

        wait_msg = await reply_msg(update, "⏳ Cloning database & starting bot...")
        try:
            proc, log_path = launch_clone_process(clone_row)
            await asyncio.sleep(1.5)
            rc = proc.poll()
            if rc is not None:
                err_tail = ""
                try:
                    with open(log_path, "r", encoding="utf-8", errors="ignore") as lf:
                        err_tail = lf.read()[-800:]
                except Exception:
                    pass
                await send_msg(
                    context.bot,
                    update.effective_chat.id,
                    f"❌ Clone exited early (code {rc}):\n<code>{esc(err_tail)}</code>",
                    reply_markup=back_kb("admin:clone_bot"),
                )
                return True
            if wait_msg:
                try:
                    await wait_msg.delete()
                except TelegramError:
                    pass
            await send_msg(
                context.bot,
                update.effective_chat.id,
                "✅ CLONE BOT STARTED!\n"
                "━━━━━━━━━━━━━━━━━━━━\n"
                f"🤖 Bot: @{esc(bot_username)}\n"
                f"👑 Admin ID: <code>{admin_id}</code>\n"
                f"🔑 Token: <code>{esc(_mask_token(token))}</code>\n"
                "━━━━━━━━━━━━━━━━━━━━\n"
                "Note: Welcome media, Demo files aur Course Videos/PDFs naye bot me Admin Panel se upload karein.",
                reply_markup=back_kb("admin:clone_bot"),
            )
        except Exception as e:
            logger.exception("clone start failed")
            await reply_msg(update, f"❌ Clone Error: {e}")
        return True

    if state == "bot_name":
        new_name = text[:64]
        try:
            await context.bot.set_my_name(name=new_name)
            set_setting("bot_name", new_name)
            await reply_msg(update, f"✅ Bot name changed to: {new_name}")
        except Exception as e:
            await reply_msg(update, f"❌ Error: {e}")
        context.user_data.pop("_manual_state", None)
        return True

    if state == "bot_photo":
        if not msg.photo:
            await reply_msg(update, "❌ Please send a photo.")
            return True
        file_id = msg.photo[-1].file_id
        try:
            tg_file = await context.bot.get_file(file_id)
            photo_bytes = bytes(await tg_file.download_as_bytearray())
            photo_file = InputFile(photo_bytes, filename="profile.jpg")
            photo_obj = {"type": "static", "photo": "attach://profile.jpg"}
            await context.bot._post(
                "setMyProfilePhoto",
                data={"photo": json.dumps(photo_obj), "profile.jpg": photo_file},
                read_timeout=60,
                write_timeout=60,
            )
            await reply_msg(update, "✅ Bot profile photo changed successfully!")
        except Exception as e:
            await reply_msg(update, f"❌ Error: {e}")
        context.user_data.pop("_manual_state", None)
        return True

    if state == "welcome_image":
        if not msg.photo:
            await reply_msg(update, "❌ Send a photo")
            return True
        set_setting("welcome_image", msg.photo[-1].file_id)
        context.user_data.pop("_manual_state", None)
        await reply_msg(
            update, "✅ Welcome image saved", reply_markup=back_kb("admin:welcome")
        )
        return True

    if state == "welcome_videos":
        tmp = context.user_data.get("wv_tmp") or []
        if len(tmp) >= 5:
            await reply_msg(update, "ℹ️ Max 5 videos. Send /done")
            return True
        if msg.video:
            tmp.append(msg.video.file_id)
            context.user_data["wv_tmp"] = tmp
            await reply_msg(
                update, f"✅ Added video {len(tmp)}/5. Send /done to finish."
            )
            return True
        await reply_msg(update, "❌ Send a video")
        return True

    if state == "demo_add":
        count = context.user_data.get("demo_count") or 0
        fid, mtype, emoji = None, None, "📎"
        if msg.video:
            fid, mtype, emoji = msg.video.file_id, "video", "🎥"
        elif msg.photo:
            fid, mtype, emoji = msg.photo[-1].file_id, "photo", "🖼"
        elif msg.animation:
            fid, mtype, emoji = msg.animation.file_id, "animation", "🎞"
        elif msg.document:
            fid, mtype, emoji = msg.document.file_id, "document", "📄"
        else:
            await reply_msg(
                update,
                "❌ Unsupported media.\n✅ Supported: photo, video, GIF, PDF/document\n📤 Send media or /done to finish.",
            )
            return True
        pid_sel = context.user_data.get("demo_plan_id", 0) or None
        add_demo_media(mtype, fid, sort_order=count, plan_id=pid_sel)
        context.user_data["demo_count"] = count + 1
        tag = "🌐 Global" if pid_sel is None else f"💎 Plan #{pid_sel}"
        await reply_msg(
            update,
            f"✅ {emoji} {mtype.capitalize()} #{count + 1} added to {tag}.\n\n📤 Send more or /done to finish.",
        )
        return True

    if state == "broadcast_content":
        content = {}
        cap_text, cap_pairs = extract_tg_emojis(msg.caption or "", msg.caption_entities)
        if cap_pairs:
            merge_emojis(cap_pairs, replace_all=False)
        if msg.photo:
            content = {"type": "photo", "file_id": msg.photo[-1].file_id, "text": cap_text}
        elif msg.video:
            content = {"type": "video", "file_id": msg.video.file_id, "text": cap_text}
        elif msg.document:
            content = {"type": "document", "file_id": msg.document.file_id, "text": cap_text}
        elif msg.audio:
            content = {"type": "audio", "file_id": msg.audio.file_id, "text": cap_text}
        elif msg.voice:
            content = {"type": "voice", "file_id": msg.voice.file_id, "text": ""}
        elif msg.animation:
            content = {"type": "animation", "file_id": msg.animation.file_id, "text": cap_text}
        elif msg.sticker:
            content = {"type": "sticker", "file_id": msg.sticker.file_id, "text": ""}
        elif msg.text:
            body_text, body_pairs = extract_tg_emojis(msg.text or "", msg.entities)
            if body_pairs:
                merge_emojis(body_pairs, replace_all=False)
            content = {"type": "text", "text": body_text}
        else:
            await reply_msg(update, "❌ Unsupported content")
            return True
        context.user_data["bc_content"] = content
        try:
            await _send_content(context.bot, update.effective_chat.id, content)
        except TelegramError as e:
            logger.warning(f"preview failed: {e}")
        kb = InlineKeyboardMarkup([
            [btn("📤 Send Now", "admin:broadcast:send", style="success")],
            [btn("❌ Cancel", "admin:broadcast:cancel", style="danger")],
        ])
        await send_msg(
            context.bot,
            update.effective_chat.id,
            "📢 Preview above. Send now?",
            reply_markup=kb,
        )
        return True

    if state == "db_import":
        if not msg.document:
            await reply_msg(update, "❌ Send a ZIP or SQLite document")
            return True
        context.user_data.pop("_manual_state", None)
        await import_from_zip(update, context, msg.document)
        return True

    if state == "admin_add":
        try:
            uid = int(text)
        except ValueError:
            await reply_msg(update, "❌ Invalid ID")
            return True
        ids = set(current_admin_ids())
        ids.add(uid)
        extras = [str(x) for x in ids if x != ADMIN_ID]
        set_setting("extra_admins", ",".join(extras))
        context.user_data.pop("_manual_state", None)
        await reply_msg(update, f"✅ Admin added: {uid}")
        return True

    if state == "admin_remove":
        try:
            uid = int(text)
        except ValueError:
            await reply_msg(update, "❌ Invalid ID")
            return True
        if uid == ADMIN_ID:
            await reply_msg(update, "❌ Cannot remove primary admin")
            return True
        ids = set(current_admin_ids())
        ids.discard(uid)
        extras = [str(x) for x in ids if x != ADMIN_ID]
        set_setting("extra_admins", ",".join(extras))
        context.user_data.pop("_manual_state", None)
        await reply_msg(update, f"✅ Admin removed: {uid}")
        return True

    return False