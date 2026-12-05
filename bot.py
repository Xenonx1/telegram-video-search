import os
import asyncio
import asyncpg
from telethon import TelegramClient, events, Button, types
from telethon.sessions import StringSession
from telethon.tl.types import (
    InputMessagesFilterVideo,
    InputBotInlineResult,
    InputBotInlineMessageText,
    InputWebDocument,
)

API_ID = int(os.environ["API_ID"])
API_HASH = os.environ["API_HASH"]
BOT_TOKEN = os.environ["BOT_TOKEN"]
SESSION_STRING = os.environ["SESSION_STRING"]
DATABASE_URL = os.environ["DATABASE_URL"]
ADMIN_ID = int(os.environ["ADMIN_ID"])
LOG_CHANNEL_ID = int(os.environ["LOG_CHANNEL_ID"])

TABLE_SOURCES = "vidbot_sources"
TABLE_PREFS = "vidbot_prefs"

user_client = TelegramClient(StringSession(SESSION_STRING), API_ID, API_HASH)
bot_client = TelegramClient("bot_session", API_ID, API_HASH)
db_pool: asyncpg.Pool = None

async def init_db():
    global db_pool
    db_pool = await asyncpg.create_pool(DATABASE_URL, min_size=1, max_size=5)
    async with db_pool.acquire() as conn:
        await conn.execute(f"""
            CREATE TABLE IF NOT EXISTS {TABLE_SOURCES} (
                chat_id BIGINT PRIMARY KEY,
                title TEXT
            );
        """)
        await conn.execute(f"""
            CREATE TABLE IF NOT EXISTS {TABLE_PREFS} (
                user_id BIGINT PRIMARY KEY,
                view_mode TEXT DEFAULT 'list'
            );
        """)

async def get_sources() -> list[tuple[int, str]]:
    async with db_pool.acquire() as conn:
        rows = await conn.fetch(f"SELECT chat_id, title FROM {TABLE_SOURCES} ORDER BY title;")
        return [(r["chat_id"], r["title"]) for r in rows]

async def get_view_mode(user_id: int) -> str:
    async with db_pool.acquire() as conn:
        val = await conn.fetchval(f"SELECT view_mode FROM {TABLE_PREFS} WHERE user_id = $1;", user_id)
        return val or "list"

async def set_view_mode(user_id: int, mode: str):
    async with db_pool.acquire() as conn:
        await conn.execute(f"""
            INSERT INTO {TABLE_PREFS} (user_id, view_mode)
            VALUES ($1, $2)
            ON CONFLICT (user_id) DO UPDATE SET view_mode = EXCLUDED.view_mode;
        """, user_id, mode)

@bot_client.on(events.NewMessage(from_users=ADMIN_ID, pattern=r"^/start(?:\s+play_(-?\d+)_(\d+))?$"))
async def start_handler(event):
    match = event.pattern_match
    chat_id_str, msg_id_str = match.group(1), match.group(2)

    if chat_id_str and msg_id_str:
        src_chat_id = int(chat_id_str)
        src_msg_id = int(msg_id_str)
        status = await event.respond("Fetching video...")
        try:
            bridged = await user_client.send_file(
                LOG_CHANNEL_ID,
                file=(await user_client.get_messages(src_chat_id, ids=src_msg_id)).media,
                caption=f"Source: `{src_chat_id}` | Msg: `{src_msg_id}`"
            )
            bot_msg = await bot_client.get_messages(LOG_CHANNEL_ID, ids=bridged.id)
            await bot_client.send_file(
                event.chat_id,
                file=bot_msg.media,
                supports_streaming=True,
                caption=bot_msg.text or ""
            )
            await status.delete()
        except Exception as e:
            await status.edit(f"Playback failed: `{e}`")
        return

    mode = await get_view_mode(event.sender_id)
    await event.respond(
        "**Video Search Bot Ready**\n\n"
        "• `/add <chat_id>` — Add channel/group ID\n"
        "• `/del <chat_id>` — Remove channel/group ID\n"
        "• `/list` — View configured sources & toggle View\n"
        f"• Current Inline Layout: **{mode.upper()}**",
        buttons=[[Button.inline(f"Switch to {'GRID' if mode == 'list' else 'LIST'} View", data=b"toggle_view")]]
    )

@bot_client.on(events.NewMessage(from_users=ADMIN_ID, pattern=r"^/add\s+(-?\d+)$"))
async def add_source_handler(event):
    chat_id = int(event.pattern_match.group(1))
    try:
        entity = await user_client.get_entity(chat_id)
        title = getattr(entity, "title", str(chat_id))
        async with db_pool.acquire() as conn:
            await conn.execute(f"""
                INSERT INTO {TABLE_SOURCES} (chat_id, title)
                VALUES ($1, $2)
                ON CONFLICT (chat_id) DO UPDATE SET title = EXCLUDED.title;
            """, chat_id, title)
        await event.respond(f"Added source: **{title}** (`{chat_id}`)")
    except Exception as e:
        await event.respond(f"Failed to resolve `{chat_id}`: `{e}`")

@bot_client.on(events.NewMessage(from_users=ADMIN_ID, pattern=r"^/del\s+(-?\d+)$"))
async def del_source_handler(event):
    chat_id = int(event.pattern_match.group(1))
    async with db_pool.acquire() as conn:
        res = await conn.execute(f"DELETE FROM {TABLE_SOURCES} WHERE chat_id = $1;", chat_id)
    if res == "DELETE 1":
        await event.respond(f"Removed source `{chat_id}`.")
    else:
        await event.respond(f"Source `{chat_id}` not found in database.")

@bot_client.on(events.NewMessage(from_users=ADMIN_ID, pattern=r"^/list$"))
async def list_sources_handler(event):
    sources = await get_sources()
    mode = await get_view_mode(event.sender_id)
    if not sources:
        await event.respond("No channels or groups configured. Use `/add -100...` to add one.")
        return

    lines = [f"• **{title}** (`{cid}`)" for cid, title in sources]
    buttons = [[Button.inline(f"❌ {title}", data=f"del_{cid}".encode())] for cid, title in sources]
    buttons.append([Button.inline(f"Layout: {mode.upper()} (Tap to Toggle)", data=b"toggle_view")])

    await event.respond(
        "**Configured Search Sources:**\n" + "\n".join(lines),
        buttons=buttons
    )

@bot_client.on(events.CallbackQuery)
async def callback_handler(event):
    if event.sender_id != ADMIN_ID:
        return

    data = event.data.decode("utf-8")
    if data == "toggle_view":
        current = await get_view_mode(event.sender_id)
        new_mode = "grid" if current == "list" else "list"
        await set_view_mode(event.sender_id, new_mode)
        await event.answer(f"Inline layout set to {new_mode.upper()}")
        await event.edit(
            f"Inline layout updated to **{new_mode.upper()}**.",
            buttons=[[Button.inline(f"Switch to {'GRID' if new_mode == 'list' else 'LIST'} View", data=b"toggle_view")]]
        )
    elif data.startswith("del_"):
        chat_id = int(data.split("_", 1)[1])
        async with db_pool.acquire() as conn:
            await conn.execute(f"DELETE FROM {TABLE_SOURCES} WHERE chat_id = $1;", chat_id)
        await event.answer(f"Deleted {chat_id}")
        await event.edit(f"Removed source `{chat_id}`.")

@bot_client.on(events.InlineQuery(from_users=ADMIN_ID))
async def inline_search_handler(event):
    query = event.text.strip()
    sources = await get_sources()
    mode = await get_view_mode(event.sender_id)
    bot_me = await bot_client.get_me()

    if not sources:
        await event.answer([], switch_pm="No sources set. Tap to configure.", switch_pm_param="start")
        return

    results = []
    for chat_id, title in sources:
        async for msg in user_client.iter_messages(
            chat_id,
            search=query if query else None,
            filter=InputMessagesFilterVideo,
            limit=15
        ):
            if not msg.video:
                continue

            doc = msg.video
            file_name = next(
                (a.file_name for a in doc.attributes if isinstance(a, types.DocumentAttributeFilename)),
                (msg.text[:45] if msg.text else f"Video #{msg.id}")
            )
            duration = next(
                (a.duration for a in doc.attributes if isinstance(a, types.DocumentAttributeVideo)),
                0
            )
            size_mb = round(doc.size / (1024 * 1024), 1)
            desc = f"{title} • {duration}s • {size_mb} MB"
            deep_link = f"https://t.me/{bot_me.username}?start=play_{chat_id}_{msg.id}"

            result_type = "photo" if mode == "grid" else "article"
            thumb = InputWebDocument(
                url="https://telegram.org/img/t_logo.png",
                size=0,
                mime_type="image/jpeg",
                attributes=[]
            )

            results.append(
                InputBotInlineResult(
                    id=f"{chat_id}_{msg.id}",
                    type=result_type,
                    title=file_name,
                    description=desc,
                    thumb=thumb,
                    content=thumb if mode == "grid" else None,
                    send_message=InputBotInlineMessageText(
                        message=f"🎬 **{file_name}**\nSource: {title} ({size_mb} MB)",
                        reply_markup=types.ReplyInlineMarkup([
                            types.KeyboardButtonRow([
                                types.KeyboardButtonUrl(text="▶️ Play in Bot Chat", url=deep_link)
                            ])
                        ])
                    )
                )
            )
            if len(results) >= 40:
                break
        if len(results) >= 40:
            break

    toggle_label = f"View: {mode.upper()} (Tap to switch)"
    await event.answer(
        results,
        cache_time=0,
        gallery=(mode == "grid"),
        switch_pm=toggle_label,
        switch_pm_param="start"
    )

async def main():
    await init_db()
    await user_client.start()
    await user_client.get_dialogs()
    await bot_client.start(bot_token=BOT_TOKEN)
    await bot_client.run_until_disconnected()

if __name__ == "__main__":
    asyncio.run(main())

