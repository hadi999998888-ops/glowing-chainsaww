import asyncio, logging, os, uuid, fcntl, html
from pathlib import Path
import aiohttp
from aiogram import Bot, Dispatcher, F
from aiogram.filters import CommandStart, Command
from aiogram.types import Message, CallbackQuery, InlineKeyboardMarkup, InlineKeyboardButton
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent
load_dotenv(ROOT / "Token.env")
TOKEN = os.getenv("BOT_TOKEN", "").strip()

def ids(value):
    result = set()
    for item in value.split(","):
        if item.strip():
            result.add(int(item.strip()))
    return result

ADMIN_IDS = ids(os.getenv("ADMIN_IDS", os.getenv("OWNER_ID", "")))
API_URL = os.getenv("API_URL", os.getenv("SITE_URL", "")).rstrip("/")
ADMIN_SECRET = os.getenv("ADMIN_SECRET", "")
PAYMENT_PHONE = os.getenv("PAYMENT_PHONE", "8-921-576-47-27")
PAYMENT_NAME = os.getenv("PAYMENT_NAME", "Рамазан.Ш")
PAYMENT_BANK = os.getenv("PAYMENT_BANK", "Сбербанк")

if not TOKEN:
    raise RuntimeError("Укажите BOT_TOKEN")
if not ADMIN_IDS:
    raise RuntimeError("Укажите ADMIN_IDS")
if not API_URL.startswith(("http://", "https://")):
    raise RuntimeError("Укажите API_URL — домен Bothost с https://")
if not ADMIN_SECRET:
    raise RuntimeError("Укажите ADMIN_SECRET")

logging.basicConfig(level=logging.INFO, format="%(asctime)s | %(levelname)s | %(message)s")
bot = Bot(TOKEN)
dp = Dispatcher()
waiting_receipt = {}
support_mode = set()
manager_reply_to = {}
giveaway_waiting = set()


def is_admin(user_id):
    return user_id in ADMIN_IDS


def menu(user_id=None):
    rows = [
        [InlineKeyboardButton(text="🛍 Каталог товаров", callback_data="catalog")],
        [InlineKeyboardButton(text="🔗 Привязать Telegram к сайту", url=API_URL)],
        [InlineKeyboardButton(text="🌐 Открыть сайт", url=API_URL)],
        [InlineKeyboardButton(text="💬 Написать менеджеру", callback_data="support")],
    ]
    if user_id is not None and is_admin(user_id):
        rows.append([InlineKeyboardButton(text="⚙️ Панель администратора", callback_data="admin_panel")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


async def api(method, path, **kwargs):
    headers = kwargs.pop("headers", {})
    timeout = aiohttp.ClientTimeout(total=25)
    async with aiohttp.ClientSession(timeout=timeout) as session:
        async with session.request(method, API_URL + path, headers=headers, **kwargs) as response:
            data = await response.json(content_type=None)
            if response.status >= 400:
                raise RuntimeError(data.get("detail", "Ошибка сайта"))
            return data


async def products():
    return await api("GET", "/api/public/products")


async def create_key(product_id, telegram_id, days, request_id):
    return await api(
        "POST", "/api/admin/keys", headers={"X-Admin-Token": ADMIN_SECRET},
        json={"days": days, "key_type": "paid", "uses": 1, "request_id": request_id,
              "note": f"Оплата товара #{product_id} Telegram {telegram_id}",
              "product_id": product_id, "telegram_id": telegram_id}
    )


async def notify_admins(message):
    results = await asyncio.gather(
        *(bot.send_message(admin_id, message, parse_mode="HTML") for admin_id in ADMIN_IDS),
        return_exceptions=True
    )
    if all(isinstance(result, Exception) for result in results):
        raise RuntimeError("Не удалось уведомить администраторов")


@dp.message(CommandStart())
async def start(message: Message):
    arg = message.text.split(maxsplit=1)[1] if len(message.text.split()) > 1 else ""
    if arg.startswith("connect_"):
        code = arg[8:]
        try:
            await api("POST", "/api/connect/complete",
                      headers={"X-Bot-Secret": ADMIN_SECRET},
                      json={"code": code, "telegram_id": message.from_user.id})
            await message.answer("✅ Telegram успешно привязан к сайту. Вернитесь на страницу сайта — вход завершится автоматически.")
        except Exception as error:
            await message.answer(f"Не удалось привязать аккаунт: {error}")
        return
    support_mode.discard(message.from_user.id)
    await message.answer(
        "<b>HAZARD STUDIO</b>\n"
        "━━━━━━━━━━━━━━━━━━\n"
        "Добро пожаловать! Здесь можно приобрести цифровые материалы и получить персональный доступ.\n\n"
        "🛍 Выберите товар, оплатите его переводом и отправьте чек. Менеджер проверит оплату вручную.\n"
        "🔒 Доступ привязывается к вашему Telegram и одному устройству.",
        reply_markup=menu(message.from_user.id), parse_mode="HTML"
    )
    if not is_admin(message.from_user.id):
        await notify_admins(f"👤 Новый пользователь: <code>{message.from_user.id}</code>")


@dp.callback_query(F.data == "catalog")
async def catalog(callback: CallbackQuery):
    try:
        items = await products()
    except Exception as error:
        await callback.message.answer(f"Не удалось загрузить каталог: {error}")
        await callback.answer()
        return
    if not items:
        await callback.message.answer("Каталог пока пуст. Загляните позже.")
    else:
        rows = []
        for product in items:
            term = "Навсегда" if not product["days"] else f'{product["days"]} дн.'
            rows.append([InlineKeyboardButton(
                text=f'{product["name"]} · {product["price"]} ₽ · {term}',
                callback_data=f'buy:{product["id"]}'
            )])
        rows.append([InlineKeyboardButton(text="↩️ Главное меню", callback_data="back")])
        await callback.message.answer(
            "🛍 <b>Каталог товаров</b>\nЦена и срок указаны для каждого товара:",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=rows), parse_mode="HTML"
        )
    await callback.answer()


@dp.callback_query(F.data.startswith("buy:"))
async def buy(callback: CallbackQuery):
    try:
        product_id = int(callback.data.split(":")[1])
        items = await products()
        product = next(item for item in items if item["id"] == product_id)
    except Exception:
        await callback.answer("Товар не найден. Обновите каталог.", show_alert=True)
        return
    waiting_receipt[callback.from_user.id] = product
    term = "навсегда" if not product["days"] else f'{product["days"]} дней'
    await callback.message.answer(
        f"🧾 <b>Ваш заказ: {product['name']}</b>\n"
        f"Сумма: <b>{product['price']} ₽</b>\nСрок: {term}\n\n"
        f"Переведите <b>{product['price']} ₽</b> по реквизитам:\n"
        f"🏦 {PAYMENT_BANK}\n📱 <code>{PAYMENT_PHONE}</code>\n👤 {PAYMENT_NAME}\n\n"
        "После перевода отправьте сюда <b>фото или файл чека</b>. Доступ выдаётся только после ручной проверки поступления денег.",
        parse_mode="HTML"
    )
    await callback.answer()


@dp.message(F.photo)
async def receipt_photo(message: Message):
    await forward_receipt(message)


@dp.message(F.document)
async def receipt_document(message: Message):
    await forward_receipt(message)


async def forward_receipt(message: Message):
    product = waiting_receipt.get(message.from_user.id)
    if not product:
        if message.from_user.id in support_mode:
            await relay_to_managers(message)
        else:
            await message.answer("Сначала выберите товар в каталоге или нажмите «Написать менеджеру».")
        return
    order_id = uuid.uuid4().hex[:8]
    username = "@" + message.from_user.username if message.from_user.username else "не указан"
    keyboard = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="✅ Подтвердить оплату", callback_data=f"ok:{message.from_user.id}:{product['id']}:{product['days']}:{order_id}")],
        [InlineKeyboardButton(text="❌ Отклонить чек", callback_data=f"no:{message.from_user.id}:{order_id}")]
    ])
    caption = (
        f"🧾 <b>Чек на проверку</b>\nТовар: {product['name']}\nСумма: {product['price']} ₽\n"
        f"Покупатель: {username}\nTelegram ID: <code>{message.from_user.id}</code>\n"
        f"Заказ: <code>{order_id}</code>\n\nПроверьте поступление в банковском приложении."
    )
    sent = 0
    for admin_id in ADMIN_IDS:
        try:
            if message.photo:
                await bot.send_photo(admin_id, message.photo[-1].file_id, caption=caption,
                                     reply_markup=keyboard, parse_mode="HTML")
            else:
                await bot.send_document(admin_id, message.document.file_id, caption=caption,
                                        reply_markup=keyboard, parse_mode="HTML")
            sent += 1
        except Exception:
            logging.exception("Receipt forwarding failed")
    if sent:
        waiting_receipt.pop(message.from_user.id, None)
        await message.answer("✅ Чек отправлен менеджеру. Напишем вам после проверки оплаты.")
    else:
        await message.answer("Не удалось отправить чек. Попробуйте ещё раз или напишите менеджеру.")


@dp.callback_query(F.data.startswith("ok:"))
async def approve(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("Нет прав", show_alert=True)
        return
    try:
        _, user_id, product_id, days, order_id = callback.data.split(":")
        user_id, product_id, days = int(user_id), int(product_id), int(days)
        product = next((item for item in await products() if item["id"] == product_id), None)
        if not product:
            raise RuntimeError("Товар удалён из каталога")
        result = await create_key(product_id, user_id, days, f"telegram-order-{order_id}")
        key = result["key"]
        await bot.send_message(
            user_id,
            f"🎉 <b>Оплата подтверждена!</b>\nТовар: <b>{product['name']}</b>\n\n"
            f"Ваш персональный ключ:\n<code>{key}</code>\n\n"
            "Откройте сайт по ссылке из главного меню, привяжите этот Telegram и введите ключ. "
            "Доступ будет закреплён за вашим аккаунтом и первым устройством.",
            parse_mode="HTML"
        )
        await callback.message.edit_caption((callback.message.caption or "") + "\n\n✅ Оплата подтверждена, доступ выдан.", parse_mode="HTML")
        await callback.answer("Доступ выдан")
    except Exception as error:
        logging.exception("Issue failed")
        await callback.answer(f"Ошибка выдачи: {str(error)[:150]}", show_alert=True)


@dp.callback_query(F.data.startswith("no:"))
async def reject(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("Нет прав", show_alert=True)
        return
    _, user_id, _ = callback.data.split(":")
    await bot.send_message(int(user_id), "❌ Чек пока не подтверждён. Если вы оплатили, нажмите «Написать менеджеру» и мы всё проверим.")
    try:
        await callback.message.edit_caption((callback.message.caption or "") + "\n\n❌ Чек отклонён.", parse_mode="HTML")
    except Exception:
        pass
    await callback.answer("Чек отклонён")


@dp.callback_query(F.data == "support")
async def support_start(callback: CallbackQuery):
    support_mode.add(callback.from_user.id)
    waiting_receipt.pop(callback.from_user.id, None)
    await callback.message.answer(
        "💬 <b>Чат с менеджером</b>\nНапишите сообщение или отправьте фото/файл. Я передам его менеджеру прямо сюда.\n\nЧтобы выйти из чата, отправьте /start.",
        parse_mode="HTML"
    )
    await callback.answer()


async def relay_to_managers(message: Message):
    user = message.from_user
    username = f"@{user.username}" if user.username else "без username"
    keyboard = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="↩️ Ответить пользователю", callback_data=f"manager_reply:{user.id}")]
    ])
    header = f"💬 <b>Сообщение менеджеру</b>\nОт: {username}\nID: <code>{user.id}</code>\n\n"
    delivered = 0
    for admin_id in ADMIN_IDS:
        try:
            if message.text:
                await bot.send_message(admin_id, header + html.escape(message.text[:3500]), reply_markup=keyboard, parse_mode="HTML")
            elif message.photo:
                await bot.send_photo(admin_id, message.photo[-1].file_id, caption=header + (message.caption or "")[:900], reply_markup=keyboard, parse_mode="HTML")
            elif message.document:
                await bot.send_document(admin_id, message.document.file_id, caption=header + (message.caption or "")[:900], reply_markup=keyboard, parse_mode="HTML")
            elif message.video:
                await bot.send_video(admin_id, message.video.file_id, caption=header + (message.caption or "")[:900], reply_markup=keyboard, parse_mode="HTML")
            else:
                await bot.send_message(admin_id, header + "Пользователь отправил неподдерживаемый тип сообщения.", reply_markup=keyboard, parse_mode="HTML")
            delivered += 1
        except Exception:
            logging.exception("Manager message forwarding failed")
    if delivered:
        await message.answer("📨 Сообщение передано менеджеру. Ответ придёт сюда в этот чат.")
    else:
        await message.answer("Не удалось доставить сообщение менеджеру. Попробуйте позже.")


@dp.callback_query(F.data.startswith("manager_reply:"))
async def manager_reply_start(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("Нет прав", show_alert=True)
        return
    user_id = int(callback.data.split(":")[1])
    manager_reply_to[callback.from_user.id] = user_id
    await callback.message.answer(f"✍️ Напишите ответ пользователю <code>{user_id}</code>. Следующее ваше сообщение будет отправлено ему.", parse_mode="HTML")
    await callback.answer("Режим ответа включён")


@dp.callback_query(F.data == "admin_panel")
async def admin_panel(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("Нет прав", show_alert=True)
        return
    keyboard = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🎁 Создать розыгрышный ключ", callback_data="giveaway_start")],
        [InlineKeyboardButton(text="↩️ Главное меню", callback_data="back")]
    ])
    await callback.message.answer("⚙️ <b>Панель администратора</b>\nРозыгрышные ключи доступны только администраторам.", reply_markup=keyboard, parse_mode="HTML")
    await callback.answer()


@dp.callback_query(F.data == "giveaway_start")
async def giveaway_start(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("Нет прав", show_alert=True)
        return
    giveaway_waiting.add(callback.from_user.id)
    await callback.message.answer(
        "🎁 Отправьте данные одной строкой в формате:\n"
        "<code>TelegramID ProductID Дни КоличествоАктиваций</code>\n\n"
        "Пример: <code>123456789 2 0 1</code>\n"
        "0 дней = навсегда. Ключ будет привязан к указанному Telegram ID и товару.",
        parse_mode="HTML"
    )
    await callback.answer()


@dp.callback_query(F.data == "back")
async def back(callback: CallbackQuery):
    await callback.message.answer("Главное меню:", reply_markup=menu(callback.from_user.id))
    await callback.answer()


@dp.message(Command("admin"))
async def admin_command(message: Message):
    if not is_admin(message.from_user.id):
        await message.answer("Нет доступа.")
        return
    await message.answer("Панель администратора:", reply_markup=InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🎁 Создать розыгрышный ключ", callback_data="giveaway_start")]
    ]))


@dp.message()
async def text_router(message: Message):
    user_id = message.from_user.id
    if is_admin(user_id):
        if user_id in manager_reply_to:
            target = manager_reply_to.pop(user_id)
            try:
                await bot.send_message(target, "💬 <b>Ответ менеджера:</b>\n\n" + html.escape(message.text or ""), parse_mode="HTML")
                await message.answer("✅ Ответ отправлен пользователю.")
            except Exception as error:
                await message.answer(f"Не удалось отправить ответ: {error}")
            return
        if user_id in giveaway_waiting:
            try:
                parts = (message.text or "").split()
                if len(parts) != 4:
                    raise ValueError("Нужно ровно 4 значения: TelegramID ProductID Дни КоличествоАктиваций")
                target_id, product_id, days, uses = map(int, parts)
                if days < 0 or uses < 1:
                    raise ValueError("Дни должны быть неотрицательными, активаций минимум 1")
                available = await products()
                product = next((item for item in available if item["id"] == product_id), None)
                if not product:
                    raise ValueError("Товар с таким ProductID не найден")
                result = await api("POST", "/api/admin/keys", headers={"X-Admin-Token": ADMIN_SECRET},
                                   json={"days": days, "key_type": "giveaway", "uses": uses,
                                         "note": f"Розыгрышный ключ для Telegram {target_id}",
                                         "product_id": product_id, "telegram_id": target_id})
                await message.answer(f"🎁 <b>Ключ создан</b>\nТовар: {product['name']}\nКлюч: <code>{result['key']}</code>\nАктиваций: {uses}", parse_mode="HTML")
            except Exception as error:
                await message.answer(f"Не удалось создать ключ: {error}\nПопробуйте ещё раз или отправьте /start.")
            finally:
                giveaway_waiting.discard(user_id)
            return
        await message.answer("Вы администратор. Используйте /admin для панели или кнопку ответа под сообщением пользователя.")
        return
    if user_id in support_mode:
        await relay_to_managers(message)
    else:
        await message.answer("Чтобы написать менеджеру, нажмите «💬 Написать менеджеру» в главном меню.", reply_markup=menu(user_id))


async def main():
    lock = open("/tmp/hazardstudio_bot_polling.lock", "w")
    try:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        logging.warning("Another bot polling process is already running.")
        return
    await bot.delete_webhook(drop_pending_updates=False)
    await dp.start_polling(bot, allowed_updates=dp.resolve_used_update_types())


if __name__ == "__main__":
    asyncio.run(main())
