import asyncio
import logging

from telegram import InlineKeyboardMarkup
from telegram.error import TelegramError

from config import LIFETIME_DAYS
from database import (
    add_plan_material,
    add_user_premium_days,
    approve_payment_db,
    clear_plan_materials,
    create_plan,
    db_backend_name,
    delete_plan,
    esc,
    fetch_all_plans,
    fetch_enabled_plans,
    fetch_payment,
    fetch_plan,
    fetch_plan_materials,
    fetch_recent_payments,
    get_dashboard_stats,
    get_setting,
    now_iso,
    reject_payment_db,
    remove_user_premium,
    search_users,
    set_setting,
    toggle_user_block,
    update_plan_fields,
)
from ui_helpers import (
    answer,
    back_kb,
    btn,
    edit_msg,
    extract_tg_emojis,
    format_inr,
    merge_emojis,
    reply_msg,
    save_plan_icon,
    send_msg,
    send_photo_msg,
    send_plan_materials,
    start_menu_keyboard,
)
from user_handlers import send_plan_demo_batch

logger = logging.getLogger(__name__)


def _short(text, limit=45):
    if not text or not str(text).strip():
        return "Default"
    s = " ".join(str(text).split())
    return s if len(s) <= limit else s[: limit - 3] + "..."


def _plan_edit_msg_and_kb(p):
    pid = p["id"]
    vdays = int(p["validity_days"])
    validity = "Lifetime" if vdays >= LIFETIME_DAYS else f"{vdays} Days"
    link = p.get("premium_link") or "Not Set"
    color = p.get("button_color") or "success"
    enabled_txt = "✅ Enabled" if p.get("enabled", 1) else "❌ Disabled"
    mats_cnt = len(fetch_plan_materials(pid))

    msg = (
        f"✏️ EDIT PLAN #{pid}\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        f"📝 Name: {esc(p['name'])}\n"
        f"💰 Price: {format_inr(p['price'])}\n"
        f"⏳ Validity: {validity}\n"
        f"🔗 Link: <code>{esc(_short(link, 40))}</code>\n"
        f"📄 Description: {esc(_short(p.get('plan_message')))}\n"
        f"💳 Pay Msg: {esc(_short(p.get('pay_message')))}\n"
        f"🎨 Color: {color.upper()} | {enabled_txt}\n"
        f"📚 Videos & PDFs: {mats_cnt} files\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        "Tap any single field below to edit just that part:"
    )
    kb = InlineKeyboardMarkup([
        [
            btn("📝 Edit Name", f"admin:plan:ef:name:{pid}", style="primary"),
            btn("💰 Edit Price", f"admin:plan:ef:price:{pid}", style="primary"),
        ],
        [
            btn("⏳ Edit Validity", f"admin:plan:ef:validity:{pid}", style="primary"),
            btn("🔗 Edit Link", f"admin:plan:ef:link:{pid}", style="primary"),
        ],
        [
            btn("📄 Edit Description", f"admin:plan:ef:msg:{pid}", style="primary"),
            btn("💳 Edit Pay Msg", f"admin:plan:ef:paymsg:{pid}", style="primary"),
        ],
        [
            btn("🎨 Button Color", f"admin:colors:plan:{pid}", style="primary"),
            btn("🔘 Toggle On/Off", f"admin:plan:toggle:{pid}", style="success"),
        ],
        [
            btn(f"📚 Videos & PDFs ({mats_cnt})", f"admin:plan:materials:{pid}", style="success"),
            btn("👁️ Preview Card", f"admin:plan:preview:{pid}", style="primary"),
        ],
        [btn("🔙 Back to Plan", f"admin:plan:view:{pid}", style="primary")],
    ])
    return msg, kb


async def admin_dashboard(q, context):
    await answer(q)
    st = get_dashboard_stats()
    best = st["best"]
    best_txt = f"{best['plan_name']} ({best['c']})" if best else "-"
    msg = (
        "📊 DASHBOARD\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        f"💾 Database: {db_backend_name()}\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        f"👥 Users: {st['users']}\n"
        f"🆓 Free: {st['free']}\n"
        f"👑 Premium: {st['premium']}\n"
        f"📅 New Today: {st['new_today']}\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        f"⏳ Pending: {st['pending']}\n"
        f"✅ Approved: {st['approved']}\n"
        f"❌ Rejected: {st['rejected']}\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        f"💰 Revenue: ₹{st['revenue']:.2f}\n"
        f"📅 Today: ₹{st['today_rev']:.2f}\n"
        f"📈 Week: ₹{st['week_rev']:.2f}\n"
        f"📊 Month: ₹{st['month_rev']:.2f}\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        f"🏆 Best Plan: {best_txt}"
    )
    kb = InlineKeyboardMarkup([
        [btn("🔄 Refresh", "admin:dashboard", style="primary")],
        [btn("🔙 Back", "admin:menu", style="primary")],
    ])
    await edit_msg(q, msg, reply_markup=kb)


async def admin_plans_view(q, context):
    await answer(q)
    plans = fetch_all_plans()
    rows = []
    if not plans:
        rows.append([btn("➕ Add Plan", "admin:plans:add", style="success")])
    for p in plans:
        st_icon = "✅" if p.get("enabled", 1) else "❌"
        rows.append([
            btn(
                f"{st_icon} {p['name']} • {format_inr(p['price'])}",
                f"admin:plan:view:{p['id']}",
                style="primary",
            ),
            btn("✏️", f"admin:plan:edit:{p['id']}", style="success", auto_icon=False),
            btn("🗑️", f"admin:plan:delete:{p['id']}", style="danger", auto_icon=False),
        ])
    rows.append([btn("➕ Add New Plan", "admin:plans:add", style="success")])
    rows.append([btn("🔙 Back", "admin:plans", style="primary")])
    await edit_msg(q, "📋 All Plans", reply_markup=InlineKeyboardMarkup(rows))


async def admin_plan_detail(q, context, pid):
    await answer(q)
    p = fetch_plan(pid)
    if p is None:
        await answer(q, "Not found", True)
        return
    link = p.get("premium_link") or "Not Set"
    vdays = int(p["validity_days"])
    validity = "Lifetime" if vdays >= LIFETIME_DAYS else f"{vdays} Days"
    mat_count = len(fetch_plan_materials(pid))
    msg = (
        f"💎 {esc(p['name'])}\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        f"💰 Price: {format_inr(p['price'])}\n"
        f"⏳ Validity: {validity}\n"
        f"🔗 Link: <code>{esc(link)}</code>\n"
        f"📄 Description: {esc(_short(p.get('plan_message'), 60))}\n"
        f"💳 Pay Msg: {esc(_short(p.get('pay_message'), 60))}\n"
        f"📚 Videos & PDFs: {mat_count} files\n"
        f"📌 Status: {'✅ Enabled' if p.get('enabled', 1) else '❌ Disabled'}"
    )
    kb = InlineKeyboardMarkup([
        [btn(f"📚 Course Videos & PDFs ({mat_count})", f"admin:plan:materials:{pid}", style="primary")],
        [btn("✏️ Edit Fields (1-Click)", f"admin:plan:edit:{pid}", style="success")],
        [btn("👁️ Preview Plan Card", f"admin:plan:preview:{pid}", style="primary")],
        [btn("🗑️ Delete Plan", f"admin:plan:delete:{pid}", style="danger")],
        [btn("🔙 Back", "admin:plans:view", style="primary")],
    ])
    await edit_msg(q, msg, reply_markup=kb)


async def admin_payments(q, context):
    await answer(q)
    rows = fetch_recent_payments(limit=30)
    lines = ["💳 Recent Payments", "━━━━━━━━━━━━━━━━━━━━"]
    for r in rows:
        uname = ("@" + r["username"]) if r.get("username") else f"id{r['user_id']}"
        lines.append(
            f"🧾 #{r['id']} | {esc(uname)} | {esc(r.get('plan_name'))} | "
            f"{format_inr(r.get('amount') or 0)} | {r['status'].upper()}"
        )
    if not rows:
        lines.append("No payments yet")
    kb = InlineKeyboardMarkup([[btn("🔙 Back", "admin:menu", style="primary")]])
    await edit_msg(q, "\n".join(lines), reply_markup=kb)


async def _notify_proof_channel_only(bot, plan_name, screenshot_file_id):
    """Post verified delivery to proof_channel only (safe for 25,000+ user bots)."""
    proof = (get_setting("proof_channel", "") or "").strip()
    if not proof:
        return
    pc = proof
    if proof.startswith(("https://t.me/", "http://t.me/", "t.me/")):
        slug = proof.rstrip("/").split("/")[-1]
        if slug.startswith("+"):
            return
        pc = "@" + slug

    caption = (
        "✅ NEW VERIFIED PURCHASE!\n\n"
        f"💎 Plan: {plan_name}\n"
        "⚡ Status: Instant Access Delivered\n\n"
        "👇 Tap below to start:"
    )
    plans = fetch_enabled_plans()
    kb = start_menu_keyboard(plans)
    try:
        if screenshot_file_id:
            await send_photo_msg(bot, pc, screenshot_file_id, caption, reply_markup=kb)
        else:
            await send_msg(bot, pc, caption, reply_markup=kb)
    except TelegramError as e:
        logger.warning(f"proof channel post failed: {e}")


async def admin_pay_approve(q, context, pid):
    await answer(q)
    payment = fetch_payment(pid)
    if payment is None:
        await answer(q, "Payment not found", True)
        return
    if payment["status"] != "pending":
        await answer(q, f"Already {payment['status']}", True)
        return

    payment = approve_payment_db(pid)
    uid = payment["user_id"]

    plan = fetch_plan(payment["plan_id"])
    link = ""
    if plan and plan.get("premium_link"):
        link = plan["premium_link"]
    if not link:
        link = get_setting("premium_channel", "") or ""
    if link.startswith("@"):
        link = f"https://t.me/{link.lstrip('@')}"

    mats = fetch_plan_materials(payment["plan_id"])
    utr_txt = (
        esc(payment["utr"])
        if (payment.get("utr") and payment["utr"].strip())
        else "<i>not provided</i>"
    )
    caption = (
        "🎉 Purchase Successful!\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        f"💎 Plan: {esc(payment['plan_name'])}\n"
        f"💰 Amount: {format_inr(payment.get('amount') or 0)}\n"
        f"🧾 Payment ID: #{pid}\n"
        f"🧾 UTR: {utr_txt}\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        "✅ Payment verified\n"
        "🔓 Course access activated!"
    )
    rows = []
    if link:
        rows.append([btn("🔓 Join Channel / Group", url=link, style="success")])
    if mats:
        rows.append([
            btn(
                f"📚 Access Videos & PDFs ({len(mats)})",
                f"user:materials:{payment['plan_id']}",
                style="primary",
            )
        ])
    kb = InlineKeyboardMarkup(rows) if rows else None

    try:
        if payment.get("screenshot_file_id"):
            await send_photo_msg(
                context.bot,
                uid,
                payment["screenshot_file_id"],
                caption,
                reply_markup=kb,
            )
        else:
            await send_msg(context.bot, uid, caption, reply_markup=kb)
    except TelegramError as e:
        logger.warning(f"user notify failed: {e}")

    asyncio.create_task(
        _notify_proof_channel_only(
            context.bot,
            payment.get("plan_name") or "",
            payment.get("screenshot_file_id"),
        )
    )

    await answer(q, "Approved ✅", True)
    try:
        await q.edit_message_reply_markup(
            reply_markup=InlineKeyboardMarkup(
                [[btn("✅ APPROVED", "noop", style="success")]]
            )
        )
    except TelegramError:
        pass


async def handle_admin_core_callback(q, context, data):
    if data == "admin:dashboard":
        await admin_dashboard(q, context)
        return True

    if data == "admin:plans":
        await answer(q)
        kb = InlineKeyboardMarkup([
            [btn("➕ Add New Plan", "admin:plans:add", style="success")],
            [btn("📋 View / Edit Plans", "admin:plans:view", style="primary")],
            [btn("🖼️ Set Plan Photo", "admin:plans:photo", style="primary")],
            [btn("🔙 Back", "admin:menu", style="primary")],
        ])
        await edit_msg(q, "💎 Plans Management", reply_markup=kb)
        return True

    if data == "admin:plans:view":
        await admin_plans_view(q, context)
        return True

    if data.startswith("admin:plan:view:"):
        await admin_plan_detail(q, context, int(data.rsplit(":", 1)[1]))
        return True

    if data.startswith("admin:plan:edit:"):
        await answer(q)
        pid = int(data.rsplit(":", 1)[1])
        p = fetch_plan(pid)
        if p is None:
            await answer(q, "Plan not found", True)
            return True
        msg, kb = _plan_edit_msg_and_kb(p)
        await edit_msg(q, msg, reply_markup=kb)
        return True

    if data.startswith("admin:plan:toggle:"):
        await answer(q)
        pid = int(data.rsplit(":", 1)[1])
        p = fetch_plan(pid)
        if p is None:
            await answer(q, "Plan not found", True)
            return True
        new_en = 0 if p.get("enabled", 1) else 1
        update_plan_fields(pid, enabled=new_en)
        await answer(q, "✅ Enabled" if new_en else "❌ Disabled", True)
        p = fetch_plan(pid)
        msg, kb = _plan_edit_msg_and_kb(p)
        await edit_msg(q, msg, reply_markup=kb)
        return True

    if data.startswith("admin:plan:preview:"):
        await answer(q, "Sending preview...")
        pid = int(data.rsplit(":", 1)[1])
        await send_plan_demo_batch(
            context.bot,
            q.message.chat_id,
            q.from_user.id,
            pid,
            context,
            send_demos=False,
        )
        return True

    if data.startswith("admin:plan:ef:"):
        await answer(q)
        parts = data.split(":")
        field = parts[3]
        pid = int(parts[4])
        p = fetch_plan(pid)
        if p is None:
            await answer(q, "Plan not found", True)
            return True
        context.user_data["edit_plan_id"] = pid
        context.user_data["_manual_state"] = f"ef:{field}"
        prompts = {
            "name": (
                f"📝 Current Name: {esc(p['name'])}\n\n"
                "Send new Plan Name (TG Premium emoji start/end me lagaoge toh button icon banega):"
            ),
            "price": f"💰 Current Price: {format_inr(p['price'])}\n\nSend new Price (number only, e.g. 99):",
            "validity": (
                f"⏳ Current Validity: {p['validity_days']} days\n\n"
                "Send number of days (e.g. 30, 90, 365) or 'lifetime':"
            ),
            "link": (
                f"🔗 Current Link: <code>{esc(p.get('premium_link') or 'Not Set')}</code>\n\n"
                "Send new Channel/Group Link (or 'clear' to remove):"
            ),
            "msg": (
                f"📄 Current Description:\n{p.get('plan_message') or 'Default Card'}\n\n"
                "Send new Plan Description (TG Premium emojis supported, or 'default' to reset):"
            ),
            "paymsg": (
                f"💳 Current Pay Message:\n{p.get('pay_message') or 'Default Pay Msg'}\n\n"
                "Send new Pay Message (TG Premium emojis supported, or 'default' to reset):"
            ),
        }
        await edit_msg(
            q,
            prompts.get(field, "Send new value:"),
            reply_markup=back_kb(f"admin:plan:edit:{pid}"),
        )
        return True

    if data.startswith("admin:plan:materials:"):
        await answer(q)
        pid = int(data.rsplit(":", 1)[1])
        p = fetch_plan(pid)
        if p is None:
            await answer(q, "Plan not found", True)
            return True
        mats = fetch_plan_materials(pid)
        v_cnt = sum(1 for m in mats if m["media_type"] == "video")
        d_cnt = sum(1 for m in mats if m["media_type"] == "document")
        o_cnt = len(mats) - v_cnt - d_cnt
        msg = (
            "📚 Course Videos & PDFs\n"
            "━━━━━━━━━━━━━━━━━━━━\n"
            f"💎 Plan: {esc(p['name'])}\n"
            f"🎥 Videos: {v_cnt} | 📄 PDFs/Docs: {d_cnt} | 📎 Other: {o_cnt}\n"
            "━━━━━━━━━━━━━━━━━━━━\n"
            "Upload educational videos & PDFs here. Buyers get instant access after approval."
        )
        kb = InlineKeyboardMarkup([
            [btn("➕ Add Videos / PDFs", f"admin:plan:mat_add:{pid}", style="success")],
            [btn("👁️ Preview All Materials", f"admin:plan:mat_view:{pid}", style="primary")],
            [btn("🗑️ Clear All Materials", f"admin:plan:mat_clear:{pid}", style="danger")],
            [btn("🔙 Back", f"admin:plan:view:{pid}", style="primary")],
        ])
        await edit_msg(q, msg, reply_markup=kb)
        return True

    if data.startswith("admin:plan:mat_add:"):
        await answer(q)
        pid = int(data.rsplit(":", 1)[1])
        context.user_data["mat_plan_id"] = pid
        context.user_data["mat_count"] = 0
        context.user_data["_manual_state"] = "plan_mat_add"
        await edit_msg(
            q,
            "📚 Send Course Videos, PDFs, Documents, Photos or Audio.\n"
            "💡 Caption me TG Premium emojis bhi use kar sakte ho.\n\n"
            "Finish karne ke liye /done bhejein.",
            reply_markup=back_kb(f"admin:plan:materials:{pid}"),
        )
        return True

    if data.startswith("admin:plan:mat_view:"):
        await answer(q)
        pid = int(data.rsplit(":", 1)[1])
        cnt = await send_plan_materials(
            context.bot, q.message.chat_id, pid, protect=False
        )
        if cnt == 0:
            await answer(q, "No videos/PDFs uploaded yet", True)
        return True

    if data.startswith("admin:plan:mat_clear:"):
        await answer(q)
        pid = int(data.rsplit(":", 1)[1])
        clear_plan_materials(pid)
        await answer(q, "✅ Materials cleared", True)
        await admin_plan_detail(q, context, pid)
        return True

    if data == "admin:plans:add":
        await answer(q)
        context.user_data["_manual_state"] = "plan_name"
        await edit_msg(
            q,
            "📝 Step 1/5 — Send Plan Name (TG Premium emoji start/end me lagaoge toh button icon banega):",
            reply_markup=back_kb("admin:plans"),
        )
        return True

    if data.startswith("admin:plan:delete:"):
        await answer(q)
        pid = int(data.rsplit(":", 1)[1])
        delete_plan(pid)
        await answer(q, "Deleted", True)
        await admin_plans_view(q, context)
        return True

    if data == "admin:plans:photo":
        await answer(q)
        context.user_data["_manual_state"] = "plan_photo"
        await edit_msg(
            q, "🖼️ Send plan photo:", reply_markup=back_kb("admin:plans")
        )
        return True

    if data == "admin:colors":
        await answer(q)
        plans = fetch_all_plans()
        rows = []
        for p in plans:
            cur = p.get("button_color") or "success"
            emoji = {"primary": "🔵", "success": "🟢", "danger": "🔴"}.get(cur, "🟢")
            rows.append([
                btn(f"{emoji} {p['name']}", f"admin:colors:plan:{p['id']}", style="primary")
            ])
        if not plans:
            rows.append([btn("No plans yet", "admin:plans", style="primary")])
        rows.append([btn("🔙 Back", "admin:menu", style="primary")])
        await edit_msg(
            q,
            "🎨 Button Color Styling\n\nPlan select karo jiska color change karna hai:",
            reply_markup=InlineKeyboardMarkup(rows),
        )
        return True

    if data.startswith("admin:colors:plan:"):
        await answer(q)
        pid = int(data.rsplit(":", 1)[1])
        p = fetch_plan(pid)
        if p is None:
            await answer(q, "Plan not found", True)
            return True
        cur = p.get("button_color") or "success"
        msg = (
            "🎨 Color Styling\n"
            "───────────────\n"
            f"💎 Plan: {esc(p['name'])}\n"
            f"🎯 Current: <code>{cur.upper()}</code>\n"
            "───────────────\n"
            "Choose a new color below:"
        )
        kb = InlineKeyboardMarkup([
            [btn("🔴 Red (Danger)", f"admin:colors:set:{pid}:danger", style="danger")],
            [btn("🟢 Green (Success)", f"admin:colors:set:{pid}:success", style="success")],
            [btn("🔵 Blue (Primary)", f"admin:colors:set:{pid}:primary", style="primary")],
            [btn("🔙 Back", f"admin:plan:edit:{pid}", style="primary")],
        ])
        await edit_msg(q, msg, reply_markup=kb)
        return True

    if data.startswith("admin:colors:set:"):
        await answer(q)
        parts = data.split(":")
        pid = int(parts[3])
        color = parts[4]
        if color not in {"primary", "success", "danger"}:
            await answer(q, "Invalid color", True)
            return True
        update_plan_fields(pid, button_color=color)
        emoji = {"primary": "🔵", "success": "🟢", "danger": "🔴"}[color]
        await answer(q, f"{emoji} Color updated to {color.upper()}", True)
        p = fetch_plan(pid)
        if p:
            msg = (
                "🎨 Color Styling\n"
                "───────────────\n"
                f"💎 Plan: {esc(p['name'])}\n"
                f"🎯 Current: <code>{color.upper()}</code>\n"
                "───────────────\n"
                "Choose a new color below:"
            )
            kb = InlineKeyboardMarkup([
                [btn("🔴 Red (Danger)", f"admin:colors:set:{pid}:danger", style="danger")],
                [btn("🟢 Green (Success)", f"admin:colors:set:{pid}:success", style="success")],
                [btn("🔵 Blue (Primary)", f"admin:colors:set:{pid}:primary", style="primary")],
                [btn("🔙 Back", f"admin:plan:edit:{pid}", style="primary")],
            ])
            await edit_msg(q, msg, reply_markup=kb)
        return True

    if data == "admin:users":
        await answer(q)
        context.user_data["_manual_state"] = "user_search"
        await edit_msg(
            q,
            "👥 Send User ID or @username to search:",
            reply_markup=back_kb("admin:menu"),
        )
        return True

    if data.startswith("admin:user:add30:"):
        await answer(q)
        uid = int(data.rsplit(":", 1)[1])
        res = add_user_premium_days(uid, 30)
        if res is None:
            await answer(q, "User not found", True)
            return True
        await answer(q, "✅ +30 days added", True)
        return True

    if data.startswith("admin:user:remove:"):
        await answer(q)
        uid = int(data.rsplit(":", 1)[1])
        remove_user_premium(uid)
        await answer(q, "✅ Premium removed", True)
        return True

    if data.startswith("admin:user:block:"):
        await answer(q)
        uid = int(data.rsplit(":", 1)[1])
        new_status = toggle_user_block(uid)
        await answer(q, f"✅ {new_status}", True)
        return True

    if data == "admin:payments":
        await admin_payments(q, context)
        return True

    if data.startswith("admin:pay:approve:"):
        await admin_pay_approve(q, context, int(data.rsplit(":", 1)[1]))
        return True

    if data.startswith("admin:pay:reject:"):
        await answer(q)
        pid = int(data.rsplit(":", 1)[1])
        context.user_data["reject_id"] = pid
        context.user_data["_manual_state"] = "reject_reason"
        await send_msg(
            context.bot,
            q.message.chat_id,
            "📝 Send rejection reason:",
            reply_markup=back_kb("admin:payments"),
        )
        return True

    return False


async def handle_admin_core_state(update, context, state):
    msg = update.message
    text = (msg.text or "").strip()

    if state.startswith("ef:"):
        field = state.split(":", 1)[1]
        pid = context.user_data.get("edit_plan_id")
        p = fetch_plan(pid) if pid else None
        if p is None:
            context.user_data.pop("_manual_state", None)
            await reply_msg(update, "❌ Plan not found")
            return True

        if field == "name":
            if not text:
                await reply_msg(update, "❌ Send a valid Plan Name")
                return True
            _, pairs = extract_tg_emojis(msg.text or "", msg.entities)
            if pairs:
                merge_emojis(pairs, replace_all=False)
                save_plan_icon(pid, pairs[0][1])
            update_plan_fields(pid, name=text)
        elif field == "price":
            try:
                price = float(text)
                if price < 0:
                    raise ValueError()
            except ValueError:
                await reply_msg(update, "❌ Send a valid price number (e.g. 99)")
                return True
            update_plan_fields(pid, price=price)
        elif field == "validity":
            if text.lower() == "lifetime":
                days = LIFETIME_DAYS
            else:
                try:
                    days = int(text)
                    if days <= 0:
                        raise ValueError()
                except ValueError:
                    await reply_msg(update, "❌ Send valid days (e.g. 30) or 'lifetime'")
                    return True
            update_plan_fields(pid, validity_days=days)
        elif field == "link":
            new_link = "" if text.lower() == "clear" else text
            update_plan_fields(pid, premium_link=new_link)
        elif field == "msg":
            if text.lower() == "default":
                pmsg = ""
            else:
                pmsg, pairs = extract_tg_emojis(msg.text or "", msg.entities)
                if pairs:
                    merge_emojis(pairs, replace_all=False)
            update_plan_fields(pid, plan_message=pmsg)
        elif field == "paymsg":
            if text.lower() == "default":
                paymsg = ""
            else:
                paymsg, pairs = extract_tg_emojis(msg.text or "", msg.entities)
                if pairs:
                    merge_emojis(pairs, replace_all=False)
            update_plan_fields(pid, pay_message=paymsg)

        context.user_data.pop("_manual_state", None)
        updated = fetch_plan(pid)
        out_msg, kb = _plan_edit_msg_and_kb(updated)
        await reply_msg(update, f"✅ Updated!\n\n{out_msg}", reply_markup=kb)
        return True

    if state == "plan_name":
        if not text:
            await reply_msg(update, "❌ Send a valid Plan Name")
            return True
        _, pairs = extract_tg_emojis(msg.text or "", msg.entities)
        if pairs:
            merge_emojis(pairs, replace_all=False)
            context.user_data["new_plan_icon_id"] = pairs[0][1]
        else:
            context.user_data.pop("new_plan_icon_id", None)
        context.user_data["new_plan_name"] = text
        context.user_data["_manual_state"] = "plan_price"
        await reply_msg(update, "💰 Step 2/5 — Send Price (₹):")
        return True

    if state == "plan_price":
        try:
            price = float(text)
        except ValueError:
            await reply_msg(update, "❌ Send a valid number")
            return True
        context.user_data["new_plan_price"] = price
        context.user_data["_manual_state"] = "plan_link"
        await reply_msg(update, "🔗 Step 3/5 — Send Channel/Group Link (or 'skip'):")
        return True

    if state == "plan_link":
        link = "" if text.lower() == "skip" else text
        context.user_data["new_plan_link"] = link
        context.user_data["_manual_state"] = "plan_msg"
        await reply_msg(
            update,
            "💎 Step 4/5 — Send Plan Description (TG Premium emojis supported, or 'skip'):",
        )
        return True

    if state == "plan_msg":
        if text.lower() == "skip":
            pmsg = ""
        else:
            pmsg, pairs = extract_tg_emojis(msg.text or "", msg.entities)
            if pairs:
                merge_emojis(pairs, replace_all=False)
        context.user_data["new_plan_msg"] = pmsg
        context.user_data["_manual_state"] = "plan_paymsg"
        await reply_msg(
            update,
            "💳 Step 5/5 — Send Pay Now message (TG Premium emojis supported, or 'skip'):",
        )
        return True

    if state == "plan_paymsg":
        if text.lower() == "skip":
            paymsg = ""
        else:
            paymsg, pairs = extract_tg_emojis(msg.text or "", msg.entities)
            if pairs:
                merge_emojis(pairs, replace_all=False)
        name = context.user_data.pop("new_plan_name", "Plan")
        price = context.user_data.pop("new_plan_price", 0)
        link = context.user_data.pop("new_plan_link", "")
        pmsg = context.user_data.pop("new_plan_msg", "")
        icon_id = context.user_data.pop("new_plan_icon_id", "")

        pid = create_plan(
            name=name,
            price=price,
            validity_days=LIFETIME_DAYS,
            premium_link=link,
            plan_message=pmsg,
            pay_message=paymsg,
            enabled=1,
            button_color="success",
        )
        if icon_id:
            save_plan_icon(pid, icon_id)
        context.user_data.pop("_manual_state", None)
        kb = InlineKeyboardMarkup([
            [btn("📚 Upload Videos & PDFs to this Plan", f"admin:plan:materials:{pid}", style="success")],
            [btn("✏️ Edit This Plan", f"admin:plan:edit:{pid}", style="primary")],
            [btn("🔙 Back to Plans", "admin:plans:view", style="primary")],
        ])
        await reply_msg(update, f"✅ Plan created: {name}", reply_markup=kb)
        return True

    if state == "plan_mat_add":
        pid = context.user_data.get("mat_plan_id")
        if not pid:
            context.user_data.pop("_manual_state", None)
            await reply_msg(update, "❌ Plan not selected")
            return True
        fid, mtype, emoji = None, None, "📎"
        if msg.video:
            fid, mtype, emoji = msg.video.file_id, "video", "🎥"
        elif msg.document:
            fid, mtype, emoji = msg.document.file_id, "document", "📄"
        elif msg.photo:
            fid, mtype, emoji = msg.photo[-1].file_id, "photo", "🖼"
        elif msg.audio:
            fid, mtype, emoji = msg.audio.file_id, "audio", "🎵"
        else:
            await reply_msg(
                update,
                "❌ Unsupported file.\n✅ Send Video, PDF/Document, Photo, or Audio.\nSend /done to finish.",
            )
            return True
        count = context.user_data.get("mat_count") or 0
        cap, pairs = extract_tg_emojis(msg.caption or "", msg.caption_entities)
        if pairs:
            merge_emojis(pairs, replace_all=False)
        add_plan_material(pid, mtype, fid, caption=cap, sort_order=count)
        context.user_data["mat_count"] = count + 1
        await reply_msg(
            update,
            f"✅ {emoji} {mtype.capitalize()} #{count + 1} saved!\n📤 Send more Videos/PDFs or /done to finish.",
        )
        return True

    if state == "plan_photo":
        if not msg.photo:
            await reply_msg(update, "❌ Send a photo")
            return True
        set_setting("plan_photo", msg.photo[-1].file_id)
        context.user_data.pop("_manual_state", None)
        await reply_msg(update, "✅ Plan photo saved")
        return True

    if state == "reject_reason":
        pid = context.user_data.pop("reject_id", None)
        reason = text or "Not verified"
        context.user_data.pop("_manual_state", None)
        if pid is None:
            await reply_msg(update, "❌ No payment selected")
            return True
        payment = fetch_payment(pid)
        if payment is None:
            await reply_msg(update, "❌ Payment not found")
            return True
        if payment["status"] != "pending":
            await reply_msg(update, f"❌ Already {payment['status']}")
            return True
        reject_payment_db(pid, reason)
        try:
            await send_msg(
                context.bot,
                payment["user_id"],
                f"❌ Payment Rejected\n\n🧾 Payment ID: #{pid}\n📝 Reason: {esc(reason)}",
            )
        except TelegramError as e:
            logger.warning(f"reject notify failed: {e}")
        await reply_msg(update, "✅ Rejected and user notified")
        return True

    if state == "user_search":
        rows = search_users(text, limit=10)
        context.user_data.pop("_manual_state", None)
        if not rows:
            await reply_msg(update, "❌ Not found")
            return True
        now = now_iso()
        for r in rows:
            prem = r.get("premium_until") and r["premium_until"] > now
            txt = (
                f"👤 {esc(r.get('first_name'))}\n"
                f"ID: <code>{r['id']}</code>\n"
                f"Username: @{esc(r.get('username'))}\n"
                f"Status: {esc(r.get('status') or 'active')}\n"
                f"Premium: {'✅' if prem else '❌'}\n"
                f"Expiry: {esc(r.get('premium_until') or '-')}"
            )
            kb = InlineKeyboardMarkup([
                [
                    btn("💎 +30 Days", f"admin:user:add30:{r['id']}", style="success"),
                    btn("❌ Remove", f"admin:user:remove:{r['id']}", style="danger"),
                ],
                [
                    btn(
                        "🚫 Block" if (r.get("status") or "active") == "active" else "✅ Unblock",
                        f"admin:user:block:{r['id']}",
                        style="primary",
                    )
                ],
            ])
            await send_msg(context.bot, update.effective_chat.id, txt, reply_markup=kb)
        return True

    return False