import asyncio
import json
import logging
import os
import re

from telegram import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    InputMediaVideo,
    MessageEntity,
)
from telegram.error import RetryAfter, TelegramError

from config import (
    AUTO_DELETE_SECONDS,
    EMOJI_FILE,
    ENABLE_PREMIUM_EMOJI,
    LIFETIME_DAYS,
)
from database import (
    WELCOME_TEXT_DEFAULT,
    current_admin_ids,
    fetch_enabled_plans,
    fetch_plan_materials,
    get_setting,
    is_clone_instance,
    set_setting,
)

logger = logging.getLogger(__name__)

EMOJI_PACK = os.getenv("EMOJI_PACK", "").strip()

PREMIUM_EMOJI_IDS = {}
_EMOJI_SORTED = []
_DB_EMOJIS_SYNCED = False


def _strip_vs(text):
    return text.replace("\ufe0f", "").replace("\ufe0e", "")


def parse_emoji_lines(raw_text):
    pairs = []
    if not raw_text:
        return pairs
    for line in str(raw_text).splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if (
            line.startswith("=")
            or line.startswith("PACK:")
            or line.startswith("TITLE:")
            or line.startswith("COUNT:")
        ):
            continue
        if ". " in line[:6]:
            parts = line.split(".", 1)
            if len(parts) == 2 and parts[0].strip().isdigit():
                line = parts[1].strip()
        bits = line.rsplit(None, 1)
        if len(bits) != 2:
            continue
        emoji_part, id_part = bits[0].strip(), bits[1].strip()
        if not id_part.isdigit() or not emoji_part:
            continue
        pairs.append((emoji_part, id_part))
    return pairs


def _load_emoji_map_from_file(path):
    m = {}
    if not os.path.exists(path):
        return m
    try:
        with open(path, "r", encoding="utf-8") as f:
            raw = f.read()
        for emoji_part, id_part in parse_emoji_lines(raw):
            if emoji_part not in m:
                m[emoji_part] = id_part
    except Exception as e:
        logger.exception(f"Failed to load emoji file: {e}")
    return m


def _load_emoji_map_from_db():
    try:
        raw = get_setting("emoji_map_json", "{}") or "{}"
        data = json.loads(raw)
        if isinstance(data, dict):
            return {
                str(k): str(v)
                for k, v in data.items()
                if k and str(v).isdigit()
            }
    except Exception:
        pass
    return {}


def _write_emoji_file(base_map):
    try:
        lines = [
            "PACK: StudyBot Premium Emojis",
            "TITLE: Custom emoji mapping",
            f"COUNT: {len(base_map)}",
            "",
        ]
        for em, cid in base_map.items():
            lines.append(f"{em}  {cid}")
        with open(EMOJI_FILE, "w", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")
    except Exception as e:
        logger.warning(f"Could not write {EMOJI_FILE}: {e}")


def reload_emojis():
    global _DB_EMOJIS_SYNCED
    file_map = _load_emoji_map_from_file(EMOJI_FILE)
    db_map = _load_emoji_map_from_db()

    merged = {}
    merged.update(file_map)
    merged.update(db_map)

    expanded = {}
    for emoji_part, id_part in merged.items():
        if emoji_part not in expanded:
            expanded[emoji_part] = id_part
        stripped = _strip_vs(emoji_part)
        if stripped and stripped not in expanded:
            expanded[stripped] = id_part

    PREMIUM_EMOJI_IDS.clear()
    PREMIUM_EMOJI_IDS.update(expanded)
    _EMOJI_SORTED[:] = sorted(PREMIUM_EMOJI_IDS.keys(), key=len, reverse=True)
    try:
        get_setting("emoji_map_json", "{}")
        _DB_EMOJIS_SYNCED = True
    except Exception:
        _DB_EMOJIS_SYNCED = False

    unique_count = len(set(PREMIUM_EMOJI_IDS.values()))
    logger.info(f"Loaded {unique_count} premium emojis")
    return unique_count


def _ensure_emojis_loaded():
    if not _DB_EMOJIS_SYNCED:
        reload_emojis()


def merge_emojis(pairs, replace_all=False):
    base_map = {} if replace_all else _load_emoji_map_from_file(EMOJI_FILE)
    if not replace_all:
        base_map.update(_load_emoji_map_from_db())
    for em, cid in pairs:
        em = str(em).strip()
        cid = str(cid).strip()
        if em and cid.isdigit():
            base_map[em] = cid

    set_setting("emoji_map_json", json.dumps(base_map, ensure_ascii=False))
    _write_emoji_file(base_map)
    return reload_emojis()


def clear_db_emojis():
    set_setting("emoji_map_json", "{}")
    _write_emoji_file({})
    return reload_emojis()


def remove_invalid_emojis(bad_ids):
    bad_set = {str(x) for x in bad_ids}
    base_map = _load_emoji_map_from_file(EMOJI_FILE)
    base_map.update(_load_emoji_map_from_db())
    cleaned = {em: cid for em, cid in base_map.items() if cid not in bad_set}
    set_setting("emoji_map_json", json.dumps(cleaned, ensure_ascii=False))
    _write_emoji_file(cleaned)
    return reload_emojis()


def get_unique_emoji_items():
    _ensure_emojis_loaded()
    seen = set()
    items = []
    for k, v in PREMIUM_EMOJI_IDS.items():
        if v not in seen:
            seen.add(v)
            items.append((k, v))
    return items


def parse_pack_name(pack_input):
    val = (pack_input or "").strip()
    if not val:
        return ""
    if "addemoji/" in val:
        val = val.split("addemoji/", 1)[1]
    elif "addstickers/" in val:
        val = val.split("addstickers/", 1)[1]
    return val.split("?", 1)[0].strip("/").strip()


async def import_emoji_pack_from_bot(bot, pack_input):
    pack_name = parse_pack_name(pack_input)
    if not pack_name:
        return 0, 0, "Invalid pack name"
    ss = await bot.get_sticker_set(pack_name)
    pairs = []
    for st in ss.stickers:
        em = getattr(st, "emoji", None)
        cid = getattr(st, "custom_emoji_id", None)
        if em and cid:
            pairs.append((em, str(cid)))
    if not pairs:
        return 0, 0, "No custom emojis found in this pack (make sure it is an Emoji Pack, not a normal Sticker Pack)."
    total = merge_emojis(pairs, replace_all=False)
    set_setting("emoji_pack_name", pack_name)
    return len(pairs), total, ss.title or pack_name


async def auto_import_configured_pack(bot):
    pack = (get_setting("emoji_pack_name", "") or EMOJI_PACK or "").strip()
    if not pack:
        return
    try:
        if not get_unique_emoji_items():
            added, total, title = await import_emoji_pack_from_bot(bot, pack)
            logger.info(f"Auto-imported {added} emojis from pack '{title}' (total: {total})")
    except Exception as e:
        logger.warning(f"auto_import_configured_pack failed: {e}")


def save_plan_icon(pid, icon_id):
    set_setting(f"plan_icon_{pid}", str(icon_id or ""))


def get_plan_icon(pid):
    val = get_setting(f"plan_icon_{pid}", "") or ""
    return val if val.isdigit() else None


def _u16_index_map(text):
    u16_map = {}
    u16_pos = 0
    for py_idx, ch in enumerate(text):
        u16_map[u16_pos] = py_idx
        u16_pos += 2 if ord(ch) > 0xFFFF else 1
    u16_map[u16_pos] = len(text)
    return u16_map


def extract_tg_emojis(text, entities):
    if not text or not entities:
        return text or "", []
    u16_map = _u16_index_map(text)
    ce_list = []
    for ent in entities:
        etype = getattr(ent, "type", None)
        cid = getattr(ent, "custom_emoji_id", None)
        if etype == MessageEntity.CUSTOM_EMOJI and cid:
            s = u16_map.get(ent.offset)
            e = u16_map.get(ent.offset + ent.length)
            if s is not None and e is not None and s < e:
                ce_list.append((s, e, str(cid)))

    if not ce_list:
        return text, []

    ce_list.sort(key=lambda x: x[0])
    out = []
    found_pairs = []
    last = 0
    for s, e, cid in ce_list:
        if s < last:
            continue
        out.append(text[last:s])
        inner = text[s:e]
        out.append(f'<tg-emoji emoji-id="{cid}">{inner}</tg-emoji>')
        found_pairs.append((inner, cid))
        last = e
    out.append(text[last:])
    return "".join(out), found_pairs


reload_emojis()


def format_inr(val):
    v = round(float(val), 2)
    if abs(v - round(v)) < 1e-6:
        return f"₹{int(round(v))}"
    return f"₹{v:.2f}"


_TAG_RE = re.compile(r'<(/?)(code|s|b|tg-emoji)(?:\s+emoji-id="(\d+)")?>')


def build_entities(text):
    _ensure_emojis_loaded()
    if not text:
        return "", []

    out = []
    stacks = {"code": [], "s": [], "b": [], "tg-emoji": []}
    spans = []
    last_end = 0
    clean_len = 0

    for match in _TAG_RE.finditer(text):
        normal_text = text[last_end:match.start()]
        out.append(normal_text)
        clean_len += len(normal_text)

        is_close = match.group(1) == "/"
        tag_type = match.group(2)
        emoji_id = match.group(3)

        if not is_close:
            stacks[tag_type].append((clean_len, emoji_id))
        else:
            if stacks[tag_type]:
                start_clean, open_eid = stacks[tag_type].pop()
                spans.append((tag_type, start_clean, clean_len, open_eid))
        last_end = match.end()

    out.append(text[last_end:])
    clean = "".join(out)

    u16 = []
    total = 0
    for ch in clean:
        u16.append(total)
        total += 2 if ord(ch) > 0xFFFF else 1
    u16.append(total)

    entities = []
    if clean:
        entities.append(
            MessageEntity(type=MessageEntity.BOLD, offset=0, length=u16[-1])
        )

    covered = []
    for tag_type, s, e, eid in spans:
        if s < len(u16) and e < len(u16):
            length = u16[e] - u16[s]
            if length <= 0:
                continue
            if tag_type == "code":
                entities.append(
                    MessageEntity(
                        type=MessageEntity.CODE, offset=u16[s], length=length
                    )
                )
            elif tag_type == "s":
                entities.append(
                    MessageEntity(
                        type=MessageEntity.STRIKETHROUGH,
                        offset=u16[s],
                        length=length,
                    )
                )
            elif tag_type == "b":
                entities.append(
                    MessageEntity(
                        type=MessageEntity.BOLD, offset=u16[s], length=length
                    )
                )
            elif tag_type == "tg-emoji" and eid and ENABLE_PREMIUM_EMOJI:
                entities.append(
                    MessageEntity(
                        type=MessageEntity.CUSTOM_EMOJI,
                        offset=u16[s],
                        length=length,
                        custom_emoji_id=str(eid),
                    )
                )
                covered.append((s, e))

    if ENABLE_PREMIUM_EMOJI and _EMOJI_SORTED:
        i = 0
        n = len(clean)
        while i < n:
            skip_to = None
            for cs, ce in covered:
                if cs <= i < ce:
                    skip_to = ce
                    break
            if skip_to is not None:
                i = skip_to
                continue

            hit = None
            for k in _EMOJI_SORTED:
                if clean.startswith(k, i):
                    hit = k
                    break
            if hit:
                cid = PREMIUM_EMOJI_IDS[hit]
                end_i = i + len(hit)
                if end_i <= n:
                    entities.append(
                        MessageEntity(
                            type=MessageEntity.CUSTOM_EMOJI,
                            offset=u16[i],
                            length=u16[end_i] - u16[i],
                            custom_emoji_id=cid,
                        )
                    )
                i = end_i
            else:
                i += 1

    entities.sort(key=lambda e: e.offset)
    return clean, entities


def replace_vars(text, plan=None, user=None):
    if not text:
        return text

    try:
        upi = get_setting("upi_id", "") or "Not Set"
    except Exception:
        upi = "Not Set"

    try:
        support = get_setting("support_id", "") or "Not Set"
    except Exception:
        support = "Not Set"

    name = "Course Plan"
    price = "₹0"
    mrp = "₹0"
    save = "₹0"
    validity = "Lifetime"
    link = "Not Set"
    user_name = "Student"
    user_id = "0"
    user_username = "No Username"

    if plan:
        try:
            raw_name = plan["name"] or "Course Plan"
            name = raw_name.split(" — ")[0].strip() if " — " in raw_name else raw_name

            price_float = float(plan["price"])
            price = format_inr(price_float)

            vdays = int(plan["validity_days"])
            validity = "Lifetime" if vdays >= LIFETIME_DAYS else f"{vdays} Days"
            link = plan.get("premium_link") or "Not Set"

            found_mrp = False
            if plan.get("plan_message"):
                m = re.search(r"MRP:\s*(?:<s>)?₹?(\d+)", plan["plan_message"])
                if m:
                    mrp_val = float(m.group(1))
                    mrp = format_inr(mrp_val)
                    save = format_inr(max(0.0, mrp_val - price_float))
                    found_mrp = True

            if not found_mrp:
                clean_name = raw_name.replace("̶", "")
                m = re.search(r"₹(\d+)", clean_name)
                if m:
                    mrp_val = float(m.group(1))
                    if mrp_val > price_float:
                        mrp = format_inr(mrp_val)
                        save = format_inr(mrp_val - price_float)
                        found_mrp = True

            if not found_mrp:
                mrp_val = price_float * 2
                mrp = format_inr(mrp_val)
                save = format_inr(mrp_val - price_float)
        except Exception:
            pass

    if user:
        try:
            user_name = user.first_name or "Student"
            user_id = str(user.id)
            user_username = f"@{user.username}" if user.username else "No Username"
        except Exception:
            pass

    reps = {
        "{name}": name,
        "{plan}": name,
        "{price}": price,
        "{amount}": price,
        "{mrp}": mrp,
        "{save}": save,
        "{validity}": validity,
        "{link}": link,
        "{upi}": upi,
        "{support}": support,
        "{user}": user_name,
        "{user_id}": user_id,
        "{username}": user_username,
        "{user_name}": user_name,
    }

    for k, v in reps.items():
        text = text.replace(k, v)
        text = text.replace(k.upper(), v)

    return text


def _extract_edge_button_icon(text):
    _ensure_emojis_loaded()
    if not text or not ENABLE_PREMIUM_EMOJI or not _EMOJI_SORTED:
        return text, None
    s = str(text).strip()
    for k in _EMOJI_SORTED:
        if s.startswith(k):
            rest = s[len(k):].strip()
            if rest:
                return rest, PREMIUM_EMOJI_IDS[k]
    for k in _EMOJI_SORTED:
        if s.endswith(k):
            rest = s[: -len(k)].strip()
            if rest:
                return rest, PREMIUM_EMOJI_IDS[k]
    return text, None


def _strip_edge_symbol_for_icon(text):
    s = str(text).strip()
    parts = s.split(None, 1)
    if len(parts) == 2 and any(ord(c) > 0x2000 for c in parts[0]):
        return parts[1].strip()
    rparts = s.rsplit(None, 1)
    if len(rparts) == 2 and any(ord(c) > 0x2000 for c in rparts[1]):
        return rparts[0].strip()
    return text


def btn(text, callback_data=None, url=None, style=None, icon_id=None, auto_icon=True):
    _ensure_emojis_loaded()
    display_text = str(text)
    resolved_icon = str(icon_id) if (icon_id and str(icon_id).isdigit()) else None

    if auto_icon:
        stripped_text, mapped_id = _extract_edge_button_icon(display_text)
        if resolved_icon is not None:
            if stripped_text != display_text:
                display_text = stripped_text
            else:
                display_text = _strip_edge_symbol_for_icon(display_text)
        elif mapped_id:
            display_text = stripped_text
            resolved_icon = mapped_id

    if not ENABLE_PREMIUM_EMOJI:
        resolved_icon = None

    kwargs = {"text": display_text}
    if callback_data is not None:
        kwargs["callback_data"] = callback_data
    if url is not None:
        kwargs["url"] = url

    extra = {}
    if style in {"primary", "success", "danger"}:
        extra["style"] = style
    if resolved_icon:
        extra["icon_custom_emoji_id"] = str(resolved_icon)

    if not extra:
        return InlineKeyboardButton(**kwargs)

    try:
        return InlineKeyboardButton(**kwargs, api_kwargs=extra)
    except TypeError:
        return InlineKeyboardButton(**kwargs)


def _strip_markup_icons(reply_markup):
    if not isinstance(reply_markup, InlineKeyboardMarkup):
        return reply_markup
    new_rows = []
    for row in reply_markup.inline_keyboard:
        new_row = []
        for b in row:
            api_kw = dict(getattr(b, "api_kwargs", None) or {})
            api_kw.pop("icon_custom_emoji_id", None)
            kw = {"text": b.text}
            if b.callback_data is not None:
                kw["callback_data"] = b.callback_data
            if b.url is not None:
                kw["url"] = b.url
            if api_kw:
                kw["api_kwargs"] = api_kw
            new_row.append(InlineKeyboardButton(**kw))
        new_rows.append(new_row)
    return InlineKeyboardMarkup(new_rows)


def back_kb(target="admin:menu"):
    return InlineKeyboardMarkup([[btn("🔙 Back", target, style="primary")]])


async def answer(q, text=None, alert=False):
    try:
        if text:
            await q.answer(text, show_alert=alert)
        else:
            await q.answer()
    except TelegramError:
        return


# ==================== AUTO-DELETE MESSAGES ====================

def auto_delete_enabled():
    try:
        return get_setting("auto_delete_msgs", "0") == "1"
    except Exception:
        return False


def _extract_msg_id(sent):
    if sent is None:
        return None
    mid = getattr(sent, "message_id", None)
    if mid is not None:
        return mid
    try:
        r = sent.get("message_id")
        if r is not None:
            return r
    except Exception:
        pass
    return None


async def _auto_delete_job(context):
    job = context.job
    chat_id = job.data.get("chat_id")
    msg_id = job.data.get("msg_id")
    try:
        await context.bot.delete_message(chat_id, msg_id)
    except Exception:
        pass


def schedule_auto_delete(context, chat_id, msg_or_id, seconds=AUTO_DELETE_SECONDS):
    if not auto_delete_enabled() or context is None:
        return
    try:
        admin_ids = [str(a) for a in current_admin_ids()]
        if str(chat_id) in admin_ids:
            return
        mid = msg_or_id if isinstance(msg_or_id, int) else _extract_msg_id(msg_or_id)
        if not mid:
            return
        if context.application is None or context.job_queue is None:
            return
        name = f"autodel_{chat_id}_{mid}"
        for j in context.job_queue.get_jobs_by_name(name):
            try:
                j.schedule_removal()
            except Exception:
                pass
        context.job_queue.run_once(
            _auto_delete_job,
            when=seconds,
            data={"chat_id": chat_id, "msg_id": mid},
            name=name,
        )
    except Exception as e:
        logger.warning(f"schedule_auto_delete failed: {e}")


# ==================== MESSAGE SENDERS ====================

async def send_msg(bot, chat_id, text, reply_markup=None):
    clean, ents = build_entities(text)
    protect = (get_setting("protect_content", "0") == "1") and (
        str(chat_id) not in [str(a) for a in current_admin_ids()]
    )
    try:
        return await bot.send_message(
            chat_id, clean, entities=ents, reply_markup=reply_markup, protect_content=protect
        )
    except TelegramError as e1:
        logger.warning(f"send_msg entities+icons failed: {e1}")

    safe_kb = _strip_markup_icons(reply_markup)
    try:
        return await bot.send_message(
            chat_id, clean, entities=ents, reply_markup=safe_kb, protect_content=protect
        )
    except TelegramError as e2:
        logger.warning(f"send_msg entities failed: {e2}")

    try:
        return await bot.send_message(
            chat_id, clean, reply_markup=safe_kb, protect_content=protect
        )
    except TelegramError as e3:
        logger.warning(f"send_msg plain failed: {e3}")

    plain = "".join(c for c in clean if ord(c) < 0x1F000)
    return await bot.send_message(
        chat_id, plain, reply_markup=safe_kb, protect_content=protect
    )


async def send_msg_autodel(bot, chat_id, text, reply_markup=None, context=None):
    sent = await send_msg(bot, chat_id, text, reply_markup=reply_markup)
    try:
        schedule_auto_delete(context, chat_id, sent)
    except Exception as e:
        logger.warning(f"autodel wrap failed: {e}")
    return sent


async def reply_msg(update, text, reply_markup=None):
    if not update.message:
        return None
    clean, ents = build_entities(text)
    protect = (get_setting("protect_content", "0") == "1") and (
        update.effective_user.id not in current_admin_ids()
    )
    try:
        return await update.message.reply_text(
            clean, entities=ents, reply_markup=reply_markup, protect_content=protect
        )
    except TelegramError as e1:
        logger.warning(f"reply_msg entities+icons failed: {e1}")

    safe_kb = _strip_markup_icons(reply_markup)
    try:
        return await update.message.reply_text(
            clean, entities=ents, reply_markup=safe_kb, protect_content=protect
        )
    except TelegramError as e2:
        logger.warning(f"reply_msg entities failed: {e2}")

    try:
        return await update.message.reply_text(
            clean, reply_markup=safe_kb, protect_content=protect
        )
    except TelegramError as e3:
        logger.warning(f"reply_msg plain failed: {e3}")

    plain = "".join(c for c in clean if ord(c) < 0x1F000)
    return await update.message.reply_text(
        plain, reply_markup=safe_kb, protect_content=protect
    )


async def reply_q(q, text, reply_markup=None):
    clean, ents = build_entities(text)
    protect = (get_setting("protect_content", "0") == "1") and (
        q.from_user.id not in current_admin_ids()
    )
    try:
        return await q.message.reply_text(
            clean, entities=ents, reply_markup=reply_markup, protect_content=protect
        )
    except TelegramError as e1:
        logger.warning(f"reply_q entities+icons failed: {e1}")

    safe_kb = _strip_markup_icons(reply_markup)
    try:
        return await q.message.reply_text(
            clean, entities=ents, reply_markup=safe_kb, protect_content=protect
        )
    except TelegramError as e2:
        logger.warning(f"reply_q entities failed: {e2}")

    try:
        return await q.message.reply_text(
            clean, reply_markup=safe_kb, protect_content=protect
        )
    except TelegramError as e3:
        logger.warning(f"reply_q plain failed: {e3}")

    plain = "".join(c for c in clean if ord(c) < 0x1F000)
    return await q.message.reply_text(
        plain, reply_markup=safe_kb, protect_content=protect
    )


async def edit_msg(q, text, reply_markup=None):
    clean, ents = build_entities(text)
    try:
        return await q.edit_message_text(clean, entities=ents, reply_markup=reply_markup)
    except TelegramError as e1:
        if "message is not modified" in str(e1).lower():
            return q.message
        logger.warning(f"edit_msg entities+icons failed: {e1}")

    safe_kb = _strip_markup_icons(reply_markup)
    try:
        return await q.edit_message_text(clean, entities=ents, reply_markup=safe_kb)
    except TelegramError as e2:
        logger.warning(f"edit_msg entities failed: {e2}")

    try:
        return await q.edit_message_text(clean, reply_markup=safe_kb)
    except TelegramError as e3:
        logger.warning(f"edit_msg plain failed: {e3}")

    plain = "".join(c for c in clean if ord(c) < 0x1F000)
    try:
        return await q.edit_message_text(plain, reply_markup=safe_kb)
    except TelegramError:
        return await reply_q(q, text, reply_markup)


async def send_photo_msg(bot, chat_id, photo, text, reply_markup=None, force_protect=None):
    clean, ents = build_entities(text)
    is_admin = str(chat_id) in [str(a) for a in current_admin_ids()]

    if force_protect is None:
        protect = (get_setting("protect_content", "0") == "1") and not is_admin
    else:
        protect = force_protect and not is_admin

    try:
        return await bot.send_photo(
            chat_id, photo, caption=clean, caption_entities=ents,
            reply_markup=reply_markup, protect_content=protect,
        )
    except TelegramError as e1:
        logger.warning(f"send_photo_msg entities+icons failed: {e1}")

    safe_kb = _strip_markup_icons(reply_markup)
    try:
        return await bot.send_photo(
            chat_id, photo, caption=clean, caption_entities=ents,
            reply_markup=safe_kb, protect_content=protect,
        )
    except TelegramError as e2:
        logger.warning(f"send_photo_msg entities failed: {e2}")

    try:
        return await bot.send_photo(
            chat_id, photo, caption=clean, reply_markup=safe_kb, protect_content=protect
        )
    except TelegramError as e3:
        logger.warning(f"send_photo_msg plain failed: {e3}")

    plain = "".join(c for c in clean if ord(c) < 0x1F000)
    return await bot.send_photo(
        chat_id, photo, caption=plain, reply_markup=safe_kb, protect_content=protect
    )


# ==================== FSUB HELPERS (STRICT / OPTIONAL / OFF) ====================

def get_fsub_url(channel, invite):
    invite = (invite or "").strip()
    channel = (channel or "").strip()
    if invite:
        if invite.startswith(("http://", "https://", "tg://")):
            return invite
        if invite.startswith("t.me/"):
            return "https://" + invite
        if invite.startswith("@"):
            return f"https://t.me/{invite.lstrip('@')}"
    if channel:
        if channel.startswith(("http://", "https://", "tg://")):
            return channel
        if channel.startswith("t.me/"):
            return "https://" + channel
        if channel.startswith("@"):
            return f"https://t.me/{channel.lstrip('@')}"
    return ""


def get_fsub_config():
    channel = (get_setting("fsub_channel", "") or "").strip()
    invite = (get_setting("fsub_invite", "") or "").strip()
    mode = (get_setting("fsub_mode", "strict") or "strict").strip().lower()
    if mode not in {"strict", "optional", "off"}:
        mode = "strict"
    raw_pct = get_setting("fsub_discount_pct", "10") or "10"
    try:
        pct = max(0.0, min(90.0, float(raw_pct)))
    except ValueError:
        pct = 10.0
    return {
        "channel": channel,
        "invite": invite,
        "url": get_fsub_url(channel, invite),
        "mode": mode,
        "discount_pct": pct,
    }


def calculate_discounted_price(price, joined):
    cfg = get_fsub_config()
    pct = cfg["discount_pct"]
    if joined and cfg["url"] and cfg["mode"] != "off" and pct > 0:
        return round(float(price) * (100.0 - pct) / 100.0, 2), pct
    return round(float(price), 2), pct


async def check_fsub_membership(bot, user_id, strict=False):
    if user_id in current_admin_ids():
        return True
    cfg = get_fsub_config()
    channel = cfg["channel"]
    if not channel:
        return True if strict else False

    target_chat = None
    if channel.lstrip("-").isdigit():
        target_chat = int(channel)
    elif channel.startswith("@"):
        target_chat = channel
    elif channel.startswith(("https://t.me/", "http://t.me/", "t.me/")):
        slug = channel.rstrip("/").split("/")[-1]
        if slug and not slug.startswith("+"):
            target_chat = "@" + slug

    if target_chat is None:
        return True if strict else False

    try:
        member = await bot.get_chat_member(target_chat, user_id)
        status = getattr(member, "status", "")
        if status in ("member", "administrator", "creator"):
            return True
        if status == "restricted" and getattr(member, "is_member", False):
            return True
        return False
    except TelegramError as e:
        logger.warning(f"FSub check failed for {target_chat}: {e}")
        return True if strict else False


async def enforce_strict_fsub(bot, chat_id, user_id):
    if chat_id <= 0 or user_id in current_admin_ids():
        return False
    cfg = get_fsub_config()
    if cfg["mode"] != "strict" or not cfg["url"]:
        return False
    joined = await check_fsub_membership(bot, user_id, strict=True)
    if joined:
        return False
    kb = InlineKeyboardMarkup([
        [btn("📢 Join Channel", url=cfg["url"], style="success")],
        [btn("✅ Verify Joined", "fsub:check", style="primary")],
    ])
    await send_msg(
        bot,
        chat_id,
        "🔒 Channel Join Required\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        "🚀 Bot use karne ke liye pehle hamara channel join karein.\n"
        "👇 Join karne ke baad Verify Joined par tap karein!",
        reply_markup=kb,
    )
    return True


async def get_optional_fsub_url(bot, chat_id):
    cfg = get_fsub_config()
    if cfg["mode"] != "optional" or not cfg["url"]:
        return None
    if chat_id > 0:
        joined = await check_fsub_membership(bot, chat_id, strict=False)
        if joined:
            return None
    return cfg["url"]


# ==================== KEYBOARDS & SCREENS ====================

def start_menu_keyboard(plans, fsub_url=None):
    rows = []
    for p in plans:
        color = p.get("button_color") or "success"
        if color not in {"primary", "success", "danger"}:
            color = "success"
        icon_id = get_plan_icon(p["id"])
        rows.append([
            btn(p["name"], f"plan:view:{p['id']}", style=color, icon_id=icon_id)
        ])
    rows.append([
        btn("📖 How to Buy", "menu:howtobuy", style="success"),
        btn("💬 Support", "menu:support", style="danger"),
    ])
    rows.append([btn("🎯 Proof of Delivery", "menu:proof", style="success")])
    if fsub_url:
        rows.append([btn("📢 Join Our Channel", url=fsub_url, style="primary")])
    return InlineKeyboardMarkup(rows)


def admin_main_keyboard():
    rows = [
        [btn("📊 Dashboard", "admin:dashboard", style="success"), btn("💎 Plans", "admin:plans", style="success")],
        [btn("🎨 Button Colors", "admin:colors", style="primary"), btn("📖 Setup Guide", "admin:guide", style="success")],
        [btn("👥 Users", "admin:users", style="primary"), btn("💳 Payments", "admin:payments", style="primary")],
        [btn("⚙️ Bot Settings", "admin:settings", style="primary"), btn("✨ Premium Emojis", "admin:emojis", style="success")],
        [btn("🖼️ Welcome Settings", "admin:welcome", style="primary"), btn("🎬 Demo Media", "admin:demo", style="danger")],
        [btn("📢 Broadcast", "admin:broadcast", style="primary"), btn("🛡 Content Protection", "admin:protect", style="primary")],
        [btn("👑 Admin Management", "admin:security", style="primary")],
        [btn("🏷 Change Bot Name", "admin:change_name", style="primary"), btn("🖼 Change Bot Photo", "admin:change_photo", style="primary")],
    ]
    if not is_clone_instance():
        rows.append([btn("🧬 Clone Bot", "admin:clone_bot", style="danger")])
    rows.extend([
        [btn("📤 Export DB+Media", "admin:db:export", style="success"), btn("📥 Import DB+Media", "admin:db:import", style="danger")],
        [btn("💾 Backup SQLite", "admin:db:backup", style="primary")],
    ])
    return InlineKeyboardMarkup(rows)


async def delete_welcome_media(bot, chat_id):
    try:
        prev = get_setting(f"last_welcome_{chat_id}", "") or ""
        if not prev:
            return
        set_setting(f"last_welcome_{chat_id}", "")
        tasks = []
        for mid in prev.split(","):
            if mid.strip():
                tasks.append(bot.delete_message(chat_id, int(mid.strip())))
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
    except Exception as e:
        logger.warning(f"delete welcome failed: {e}")


async def send_start_screen(bot, chat_id, context=None, skip_fsub=False):
    if not skip_fsub:
        if await enforce_strict_fsub(bot, chat_id, chat_id):
            return

    welcome_image = get_setting("welcome_image", "") or ""
    welcome_videos_raw = get_setting("welcome_videos", "") or ""
    welcome_text = get_setting("welcome_text", WELCOME_TEXT_DEFAULT) or WELCOME_TEXT_DEFAULT

    try:
        chat = await bot.get_chat(chat_id)
        user_name = chat.first_name or "Student"
        welcome_text = welcome_text.replace("{user}", user_name).replace("{User}", user_name)
    except Exception:
        welcome_text = welcome_text.replace("{user}", "Student").replace("{User}", "Student")

    plans = fetch_enabled_plans()
    is_admin = str(chat_id) in [str(a) for a in current_admin_ids()]
    protect = (get_setting("protect_content", "0") == "1") and not is_admin

    await delete_welcome_media(bot, chat_id)
    sent_ids = []
    if welcome_image:
        try:
            msg = await bot.send_photo(chat_id, welcome_image, protect_content=protect)
            sent_ids.append(str(msg.message_id))
        except TelegramError as e:
            logger.warning(f"welcome_image send failed: {e}")
    if welcome_videos_raw:
        try:
            vids = json.loads(welcome_videos_raw)
        except Exception:
            vids = []
        vids = [v for v in vids if v]
        if vids:
            media = [InputMediaVideo(v) for v in vids[:10]]
            try:
                msgs = await bot.send_media_group(chat_id, media=media, protect_content=protect)
                for m in msgs:
                    sent_ids.append(str(m.message_id))
            except TelegramError as e:
                logger.warning(f"welcome_videos send failed: {e}")

    fsub_url = await get_optional_fsub_url(bot, chat_id)
    kb = start_menu_keyboard(plans, fsub_url=fsub_url)
    main_msg = await send_msg(bot, chat_id, welcome_text, reply_markup=kb)
    try:
        if context is not None and auto_delete_enabled():
            for mid in sent_ids:
                try:
                    schedule_auto_delete(context, chat_id, int(mid))
                except Exception:
                    pass
            if main_msg is not None:
                schedule_auto_delete(context, chat_id, main_msg)
    except Exception as e:
        logger.warning(f"welcome autodel failed: {e}")
    try:
        if sent_ids and main_msg:
            set_setting(f"last_welcome_{chat_id}", ",".join(sent_ids))
    except Exception as e:
        logger.warning(f"save welcome ids failed: {e}")


async def send_plan_materials(bot, chat_id, pid, protect=True):
    rows = fetch_plan_materials(pid)
    if not rows:
        return 0
    is_admin = str(chat_id) in [str(a) for a in current_admin_ids()]
    effective_protect = protect and not is_admin
    sent_count = 0
    for r in rows:
        mtype = r["media_type"]
        fid = r["file_id"]
        cap = r.get("caption") or ""
        clean_cap, ents = build_entities(cap) if cap else ("", [])
        for _ in range(3):
            try:
                if mtype == "video":
                    await bot.send_video(
                        chat_id, fid,
                        caption=clean_cap or None,
                        caption_entities=ents if clean_cap else None,
                        protect_content=effective_protect,
                    )
                elif mtype == "document":
                    await bot.send_document(
                        chat_id, fid,
                        caption=clean_cap or None,
                        caption_entities=ents if clean_cap else None,
                        protect_content=effective_protect,
                    )
                elif mtype == "photo":
                    await bot.send_photo(
                        chat_id, fid,
                        caption=clean_cap or None,
                        caption_entities=ents if clean_cap else None,
                        protect_content=effective_protect,
                    )
                elif mtype == "audio":
                    await bot.send_audio(
                        chat_id, fid,
                        caption=clean_cap or None,
                        caption_entities=ents if clean_cap else None,
                        protect_content=effective_protect,
                    )
                sent_count += 1
                break
            except RetryAfter as e:
                await asyncio.sleep(float(e.retry_after) + 0.5)
            except TelegramError as e:
                logger.warning(f"send_plan_materials failed ({mtype}): {e}")
                break
        await asyncio.sleep(0.08)
    return sent_count