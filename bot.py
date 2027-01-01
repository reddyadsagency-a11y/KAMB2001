import asyncio
import json
import logging

from telegram import Update
from telegram.error import TelegramError
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    MessageHandler,
    filters,
)

from admin_handlers import (
    boot_active_clones,
    handle_admin_callback,
    handle_admin_state,
)
from config import BOT_TOKEN
from database import (
    admin_only,
    db_backend_name,
    fetch_all_demos,
    fetch_enabled_plans,
    get_active_user_ids,
    get_setting,
    init_db,
    is_user_blocked,
    log_event,
    register_user,
    set_setting,
)
from ui_helpers import (
    admin_main_keyboard,
    answer,
    auto_import_configured_pack,
    back_kb,
    delete_welcome_media,
    enforce_strict_fsub,
    reload_emojis,
    reply_msg,
    send_msg,
    send_start_screen,
    start_menu_keyboard,
)
from user_handlers import (
    delete_plan_demo_msgs,
    handle_user_callback,
    mycourses_cmd,
    start,
    verify_handle_message,
)

logging.basicConfig(
    level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s"
)
logger = logging.getLogger(__name__)

AUTO_PROMO_MESSAGES = [
    "🎓 Naye Study Courses & PDF Notes available hain!\n\n📚 HD Video Lectures + Organized PDFs\n🚀 Instant Access after verification\n\n👇 Niche button se apna course dekhein:",
    "📚 Kya aapne latest Notes & Video Batches check kiye?\n\n✅ Direct Telegram delivery\n🔒 Safe & Organized Study Material\n\n👇 Niche click karke plans dekhein:",
    "🚀 Exam Prep & Skill Courses — Instant Access!\n\n🎥 Step-by-step Videos\n📄 Downloadable / Protected PDFs\n\n👇 Apna plan select karein:",
]

_APP_CONTEXT = None


def set_app_context(app):
    global _APP_CONTEXT
    _APP_CONTEXT = app


def get_app_context():
    return _APP_CONTEXT


async def admin_cmd(update, context):
    if not update.message:
        return
    if not admin_only(update):
        await reply_msg(update, "⛔ Admin only")
        return
    await send_msg(
        context.bot,
        update.effective_chat.id,
        f"👑 Admin Panel\n💾 Database: {db_backend_name()}\n\nChoose an option below:",
        reply_markup=admin_main_keyboard(),
    )


async def done_cmd(update, context):
    if not update.message:
        return
    state = context.user_data.get("_manual_state")
    if state == "welcome_videos":
        tmp = context.user_data.get("wv_tmp") or []
        set_setting("welcome_videos", json.dumps(tmp))
        context.user_data.pop("_manual_state", None)
        context.user_data.pop("wv_tmp", None)
        await reply_msg(
            update,
            f"✅ Saved {len(tmp)} welcome videos",
            reply_markup=back_kb("admin:welcome"),
        )
        return
    if state == "demo_add":
        count = context.user_data.pop("demo_count", 0)
        context.user_data.pop("_manual_state", None)
        await reply_msg(
            update,
            f"✅ Added {count} demo media",
            reply_markup=back_kb("admin:demo"),
        )
        return
    if state == "plan_mat_add":
        count = context.user_data.pop("mat_count", 0)
        pid = context.user_data.pop("mat_plan_id", None)
        context.user_data.pop("_manual_state", None)
        kb = (
            back_kb(f"admin:plan:materials:{pid}")
            if pid
            else back_kb("admin:plans:view")
        )
        await reply_msg(
            update,
            f"✅ Added {count} course videos/PDFs to plan!",
            reply_markup=kb,
        )
        return
    await reply_msg(update, "ℹ️ Nothing to finish")


async def callback(update, context):
    q = update.callback_query
    if q is None:
        return
    data = q.data or ""
    if data.startswith("noop"):
        await answer(q)
        return

    if q.message:
        asyncio.create_task(
            delete_welcome_media(context.bot, q.message.chat_id)
        )
        if not data.startswith("admin:"):
            asyncio.create_task(
                delete_plan_demo_msgs(context.bot, q.message.chat_id, context)
            )

    if not data.startswith("admin:") and q.from_user:
        if is_user_blocked(q.from_user.id):
            await answer(q, "⛔ Blocked", True)
            return

    try:
        if data.startswith("admin:"):
            if not admin_only(update):
                await answer(q, "⛔ Admin only", True)
                return
            await handle_admin_callback(q, context, data)
            return

        handled = await handle_user_callback(q, context, data)
        if not handled:
            await answer(q, "Invalid", True)
    except Exception as e:
        logger.exception("callback error")
        log_event("callback error", str(e))
        try:
            await answer(q, "❌ Error", True)
        except TelegramError:
            pass


async def message_router(update, context):
    if not update.message:
        return

    asyncio.create_task(
        delete_welcome_media(context.bot, update.effective_chat.id)
    )

    state = context.user_data.get("_manual_state")
    if admin_only(update) and state:
        try:
            if await handle_admin_state(update, context, state):
                return
        except Exception as e:
            logger.exception(f"admin state error: {e}")
            await reply_msg(update, f"❌ Error: {e}")
            return

    if update.effective_user:
        if is_user_blocked(update.effective_user.id):
            await reply_msg(update, "⛔ You are blocked.")
            return
        if await enforce_strict_fsub(
            context.bot, update.effective_chat.id, update.effective_user.id
        ):
            return

    if context.user_data.get("verify_state"):
        try:
            if await verify_handle_message(update, context):
                return
        except Exception as e:
            logger.exception(f"verify handler error: {e}")
            return

    text = (update.message.text or "").strip()
    if text in ("💎 GET PREMIUM", "📚 COURSES"):
        if update.effective_user:
            register_user(update.effective_user)
        await send_start_screen(
            context.bot, update.effective_chat.id, context=context
        )
        return

    if text in ("🎬 FREE DEMO", "🆓 FREE DEMO"):
        rows = fetch_all_demos()
        if not rows:
            await reply_msg(update, "😕 No demos available")
            return
        protect = (get_setting("protect_content", "0") == "1") and not admin_only(
            update
        )
        for r in rows:
            try:
                mt = r.get("media_type")
                fid = r.get("file_id")
                if not fid:
                    continue
                if mt == "video":
                    await context.bot.send_video(
                        update.effective_chat.id, fid, protect_content=protect
                    )
                elif mt == "photo":
                    await context.bot.send_photo(
                        update.effective_chat.id, fid, protect_content=protect
                    )
                elif mt == "animation":
                    await context.bot.send_animation(
                        update.effective_chat.id, fid, protect_content=protect
                    )
                else:
                    await context.bot.send_document(
                        update.effective_chat.id, fid, protect_content=protect
                    )
            except TelegramError as e:
                logger.warning(f"demo send fail: {e}")
        return

    if update.effective_user:
        register_user(update.effective_user)


async def send_promo_messages(app):
    promo_index = 0
    while True:
        await asyncio.sleep(1800)
        try:
            if get_setting("auto_promo", "0") != "1":
                continue

            user_ids = get_active_user_ids(target="all")
            plans = fetch_enabled_plans()
            if not user_ids or not plans:
                continue

            kb = start_menu_keyboard(plans)
            msg_text = AUTO_PROMO_MESSAGES[
                promo_index % len(AUTO_PROMO_MESSAGES)
            ]
            promo_index += 1

            sem = asyncio.Semaphore(20)

            async def send_one(uid):
                async with sem:
                    try:
                        await send_msg(app.bot, uid, msg_text, reply_markup=kb)
                    except Exception:
                        pass

            await asyncio.gather(*(send_one(u) for u in user_ids))
            logger.info(f"Auto Promo sent to {len(user_ids)} users.")
        except Exception as e:
            logger.error(f"Auto promo error: {e}")


async def post_init(app):
    init_db()
    reload_emojis()
    await auto_import_configured_pack(app.bot)
    set_app_context(app)
    log_event("Bot started", db_backend_name())
    boot_active_clones()
    asyncio.create_task(send_promo_messages(app))
    try:
        me = await app.bot.get_me()
        logger.info(
            f"Bot started as @{me.username} ({me.id}) | DB: {db_backend_name()}"
        )
    except TelegramError as e:
        logger.warning(f"get_me failed: {e}")


def build_app():
    app = (
        Application.builder()
        .token(BOT_TOKEN)
        .post_init(post_init)
        .concurrent_updates(True)
        .connection_pool_size(256)
        .read_timeout(60.0)
        .write_timeout(60.0)
        .build()
    )
    if getattr(app, "job_queue", None) is None:
        try:
            from telegram.ext import JobQueue

            app.job_queue = JobQueue()
            app.job_queue.set_application(app)
            app.job_queue.start()
        except Exception as e:
            logger.warning(f"JobQueue install failed: {e}")

    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("mycourses", mycourses_cmd))
    app.add_handler(CommandHandler("courses", mycourses_cmd))
    app.add_handler(CommandHandler("admin", admin_cmd))
    app.add_handler(CommandHandler("done", done_cmd))
    app.add_handler(CallbackQueryHandler(callback))
    app.add_handler(
        MessageHandler(filters.ALL & ~filters.COMMAND, message_router)
    )
    return app


if __name__ == "__main__":
    init_db()
    build_app().run_polling(
        allowed_updates=Update.ALL_TYPES,
        drop_pending_updates=True,
        poll_interval=0.5,
        timeout=30,
    )