import datetime
import logging
import random
import os
import asyncmy

from telegram import Update, ReplyKeyboardMarkup, InlineKeyboardMarkup, InlineKeyboardButton
from telegram.ext import (
    Application,
    CommandHandler,
    MessageHandler,
    CallbackQueryHandler,
    ConversationHandler,
    ContextTypes,
    filters
)
from telegram.constants import ParseMode

# --- ⚠️ KONFIGURASI BOT & DATABASE (WAJIB GANTI) ⚠️ ---

# GANTI DENGAN TOKEN ASLI ANDA
TOKEN = os.getenv("ALTOCASH_BOT_TOKEN", "YOUR_TELEGRAM_BOT_TOKEN_HERE") 

# KONFIGURASI DATABASE MYSQL
DB_CONFIG = {
    'host': 'localhost',
    'user': 'your_mysql_user',     
    'password': 'your_mysql_password', 
    'database': 'altocash_db',      
    'autocommit': True
}

# --- KONFIGURASI LOGGING ---
logging.basicConfig(format='%(asctime)s - %(name)s - %(levelname)s - %(message)s', level=logging.INFO)
logger = logging.getLogger(__name__)

# --- DEFINISI TAHAPAN (STATES) UNTUK CONVERSATION HANDLER ---
NOMINAL, METODE, DETAIL_TRANSFER, BUKTI_TRANSFER = range(4) # Topup States
TARIK_NOMINAL, TARIK_METHOD, TARIK_DETAILS = range(4, 7) # Tarik States (Tidak diimplementasikan secara penuh di sini)
MULAI_IKLAN, KIRIM_BUKTI_IKLAN = range(7, 9) # Tugas Iklan States (Tidak diimplementasikan secara penuh di sini)
PILIH_VIP_LEVEL = 9 # VIP States

# --- KONSTANTA APLIKASI ---
MIN_TOPUP_NOMINAL = 10000
BONUS_REFERRAL_AMOUNT = 500
DAILY_BONUS = 50 
AUTO_APPROVE_DELAY = 10 * 60 # 10 menit dalam detik untuk persetujuan Topup

VIP_MODIFIERS = { 0: 1, 1: 2, 2: 3, 3: 4 }
VIP_UPGRADE_COST = { 1: 50000, 2: 150000, 3: 300000 }

PAYMENT_METHODS = {
    'dana': {'nama': 'DANA', 'nomor': '0812-XXXX-7890 (a.n DANI)'},
    'gopay': {'nama': 'GOPAY', 'nomor': '0857-XXXX-1234 (a.n VINA)'},
}

# --- KEYBOARD DEFINITIONS ---

keyboard_menu_utama = [['Bonus', 'Tugas', 'Profil'], ['Saldo'], ['Channel', 'Group', 'Peraturan Aplikasi']]
markup_menu_utama = ReplyKeyboardMarkup(keyboard_menu_utama, resize_keyboard=True, one_time_keyboard=False)

markup_bonus = InlineKeyboardMarkup([[InlineKeyboardButton(f"💰 Claim Bonus Harian (Rp.{DAILY_BONUS})", callback_data='BONUS_CLAIM')], [InlineKeyboardButton(f"🔗 Share Link Referral (Rp{BONUS_REFERRAL_AMOUNT})", callback_data='BONUS_REFERRAL')], [InlineKeyboardButton("<< Kembali ke Menu Utama", callback_data='MENU_UTAMA')]])
markup_saldo = InlineKeyboardMarkup([[InlineKeyboardButton("💳 Topup Saldo", callback_data='SALDO_TOPUP')], [InlineKeyboardButton("💵 Tarik Saldo", callback_data='SALDO_TARIK')], [InlineKeyboardButton("<< Kembali ke Menu Utama", callback_data='MENU_UTAMA')]])
markup_tugas = InlineKeyboardMarkup([[InlineKeyboardButton("▶️ Tonton Video YouTube", callback_data='TUGAS_YOUTUBE')], [InlineKeyboardButton("🖱️ Klik Iklan", callback_data='TUGAS_IKLAN')], [InlineKeyboardButton("<< Kembali ke Menu Utama", callback_data='MENU_UTAMA')]])
markup_upgrade_vip = InlineKeyboardMarkup([[InlineKeyboardButton("⭐ Upgrade Level VIP", callback_data='VIP_UPGRADE')], [InlineKeyboardButton("<< Kembali ke Menu Utama", callback_data='MENU_UTAMA')]])

# --- FUNGSI UTILITY ---

def format_rupiah(amount):
    """Fungsi pembantu untuk memformat mata uang."""
    return f"Rp{amount:,.0f}".replace(",", ".")

# ----------------------------------------------------
# 💾 FUNGSI KONEKSI DAN INTERAKSI DATABASE (ASYNC) 
# ----------------------------------------------------

async def get_db_connection():
    """Membuat koneksi asinkron ke database MySQL."""
    try:
        conn = await asyncmy.connect(**DB_CONFIG)
        return conn
    except Exception as e:
        logger.error(f"Gagal terhubung ke database: {e}")
        return None

async def ensure_user_exists(user_id, first_name, referrer_id=None):
    """Memastikan user terdaftar di tabel users."""
    conn = await get_db_connection()
    if conn is None: return

    try:
        async with conn.cursor(dictionary=True) as cursor:
            await cursor.execute("SELECT * FROM users WHERE user_id = %s", (user_id,))
            user = await cursor.fetchone()

            if user is None:
                if referrer_id:
                    logger.info(f"User {user_id} direferensikan oleh {referrer_id}")
                await cursor.execute(
                    "INSERT INTO users (user_id, nama_telegram, referrer_id) VALUES (%s, %s, %s)",
                    (user_id, first_name, referrer_id)
                )
                await conn.commit()
    except Exception as e:
        logger.error(f"Error ensure_user_exists: {e}")
    finally:
        if conn: await conn.close()

async def get_user_profile_data(user_id):
    """Mengambil semua data profil dari tabel users."""
    conn = await get_db_connection()
    default_data = {'saldo': 0.0, 'tgl_gabung': datetime.date.today(), 'total_tugas_selesai': 0, 'total_referral': 0, 'status_level': 'Bronze', 'vip_level': 0, 'last_claim_date': None}
    if conn is None: return default_data

    try:
        async with conn.cursor(dictionary=True) as cursor:
            await cursor.execute("SELECT * FROM users WHERE user_id = %s", (user_id,))
            user_data = await cursor.fetchone()
            if user_data:
                return {
                    'saldo': float(user_data['saldo']),
                    'tgl_gabung': user_data['tgl_gabung'].date() if user_data['tgl_gabung'] else datetime.date.today(),
                    'vip_level': user_data['vip_level'],
                    'last_claim_date': user_data['last_claim_date'].date() if user_data['last_claim_date'] else None,
                    # ... (ambil data lain yang diperlukan)
                }
            return default_data
    except Exception as e:
        logger.error(f"Error get_user_profile_data: {e}")
        return default_data
    finally:
        if conn: await conn.close()

async def update_user_saldo_and_claim_date(user_id, new_saldo, current_date):
    """Update Saldo dan Tanggal Klaim Harian."""
    conn = await get_db_connection()
    if conn is None: return

    try:
        async with conn.cursor() as cursor:
            await cursor.execute(
                "UPDATE users SET saldo = %s, last_claim_date = %s WHERE user_id = %s",
                (new_saldo, current_date, user_id)
            )
            await conn.commit()
    except Exception as e:
        logger.error(f"Error update_user_saldo_and_claim_date: {e}")
    finally:
        if conn: await conn.close()

async def update_user_vip_level(user_id, new_vip_level, cost_to_pay, new_saldo):
    """Update level VIP pengguna dan catat transaksi upgrade."""
    conn = await get_db_connection()
    if conn is None: return

    try:
        await conn.begin()
        async with conn.cursor() as cursor:
            # 1. Catat transaksi (pengurangan saldo)
            await cursor.execute(
                """
                INSERT INTO transactions (user_id, type, amount, status, description)
                VALUES (%s, %s, %s, %s, %s)
                """,
                (user_id, 'VIP_UPGRADE', -cost_to_pay, 'APPROVED', f'Upgrade ke VIP {new_vip_level}')
            )
            # 2. Update status VIP dan saldo
            await cursor.execute(
                "UPDATE users SET vip_level = %s, saldo = %s, vip_upgrade_date = %s WHERE user_id = %s",
                (new_vip_level, new_saldo, datetime.date.today(), user_id)
            )
            await conn.commit()
    except Exception as e:
        await conn.rollback()
        logger.error(f"Error update_user_vip_level: {e}")
    finally:
        if conn: await conn.close()

async def insert_pending_transaction(user_id, tx_type, amount, description, status, details=None):
    """Memasukkan transaksi dengan status SCHEDULED/PENDING/APPROVED."""
    conn = await get_db_connection()
    if conn is None: return 0 

    try:
        await conn.begin()
        async with conn.cursor() as cursor:
            # 1. Masukkan ke tabel transactions
            await cursor.execute(
                """
                INSERT INTO transactions (user_id, type, amount, status, description)
                VALUES (%s, %s, %s, %s, %s)
                """,
                (user_id, tx_type, amount, status, description)
            )
            transaction_id = cursor.lastrowid

            # 2. Jika Topup, masukkan ke topup_details
            if tx_type == 'TOPUP' and details:
                 await cursor.execute(
                    """
                    INSERT INTO topup_details (transaction_id, payment_method, sender_detail, proof_file_id)
                    VALUES (%s, %s, %s, %s)
                    """,
                    (transaction_id, details['metode'], details['detail_pengirim'], details['bukti_file_id'])
                )
            await conn.commit()
            return transaction_id
    except Exception as e:
        await conn.rollback()
        logger.error(f"Error insert_pending_transaction: {e}")
        return 0
    finally:
        if conn: await conn.close()

# ----------------------------------------------------
# ⏰ FUNGSI JOB QUEUE (AUTO-APPROVE TOPUP)
# ----------------------------------------------------

async def approve_topup_job(context: ContextTypes.DEFAULT_TYPE):
    """Fungsi yang dipanggil setelah 10 menit untuk menyetujui Topup."""
    
    user_id = context.job.data['user_id']
    tx_id = context.job.data['tx_id']
    amount = context.job.data['amount']
    
    conn = await get_db_connection()
    if conn is None: return
    
    try:
        # Ambil saldo terbaru (penting!)
        user_data = await get_user_profile_data(user_id)
        current_saldo = user_data['saldo']
        new_saldo = current_saldo + amount
        
        await conn.begin()
        async with conn.cursor() as cursor:
            
            # 1. Update Status Transaksi menjadi APPROVED (cegah double approve)
            await cursor.execute(
                "UPDATE transactions SET status = 'APPROVED', processed_at = %s WHERE id = %s AND user_id = %s AND status = 'SCHEDULED'",
                (datetime.datetime.now(), tx_id, user_id)
            )
            # Cek apakah ada baris yang ter-update (transaksi SCHEDULED yang valid)
            if cursor.rowcount == 0:
                # Jika tidak ada yang terupdate, berarti status sudah berubah (misal REJECTED oleh Admin jika ada)
                logger.warning(f"JOB WARNING: Topup {tx_id} GAGAL diapprove otomatis. Status bukan SCHEDULED.")
                await conn.rollback()
                return

            # 2. Update Saldo User
            await cursor.execute(
                "UPDATE users SET saldo = %s WHERE user_id = %s",
                (new_saldo, user_id)
            )

        await conn.commit()
        logger.info(f"JOB SUKSES: Transaksi Topup {tx_id} disetujui otomatis. Saldo user {user_id} menjadi {new_saldo}")
        
        # Kirim notifikasi ke pengguna
        pesan_notifikasi = (
            f"✅ **Topup Anda Telah Berhasil Diterima!**\n"
            f"ID Transaksi: `{tx_id}`\n"
            f"Nominal: **{format_rupiah(amount)}**\n"
            f"Saldo Terbaru Anda: **{format_rupiah(new_saldo)}**"
        )
        await context.bot.send_message(chat_id=user_id, text=pesan_notifikasi, parse_mode=ParseMode.MARKDOWN)

    except Exception as e:
        await conn.rollback()
        logger.error(f"JOB ERROR: Gagal menyetujui Topup {tx_id}: {e}")
    finally:
        if conn: await conn.close()

# ----------------------------------------------------
# 🤖 HANDLER TELEGRAM (START, NAVIGASI, BONUS)
# ----------------------------------------------------

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Mengirim pesan selamat datang dan memastikan user terdaftar."""
    user = update.effective_user
    referrer_id = None
    if context.args and context.args[0].startswith('ref_'):
        try:
            referrer_id = int(context.args[0].split('_')[1])
            if referrer_id == user.id: referrer_id = None
        except ValueError: pass
    
    await ensure_user_exists(user.id, user.first_name, referrer_id)
    pesan_sambutan = (
        f"👋 Halo, **{user.first_name}**! Selamat datang di **ALTOCASH Bot**! 🚀\n\n"
        "ALTOCASH adalah platform yang memudahkan Anda mendapatkan saldo dan penghasilan tambahan. Silakan pilih menu di bawah ini:"
    )
    await update.message.reply_text(pesan_sambutan, reply_markup=markup_menu_utama, parse_mode=ParseMode.MARKDOWN)

async def handle_menu_click(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Menangani klik menu utama."""
    text = update.message.text
    if text == 'Profil': await show_user_profile(update, context)
    elif text == 'Saldo': await show_saldo_menu(update, context)
    elif text == 'Bonus': await show_bonus_menu(update, context)
    elif text == 'Tugas': await show_task_menu(update, context)
    # ... (Handler menu lainnya)
    else: await update.message.reply_text("Pilihan tidak valid. Silakan gunakan tombol di bawah.")

async def navigate_to_main_menu(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    await query.edit_message_text("Anda kembali ke Menu Utama. Silakan pilih aksi:", reply_markup=markup_menu_utama)

async def show_saldo_menu(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if query:
        await query.answer()
        await query.edit_message_text("Anda di menu Saldo. Mau Topup atau Tarik?", reply_markup=markup_saldo)
    else:
        await update.message.reply_text("Anda di menu Saldo. Mau Topup atau Tarik?", reply_markup=markup_saldo)

async def show_user_profile(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    db_data = await get_user_profile_data(user.id)
    vip_level = db_data['vip_level']
    
    pesan_profil = (
        f"👤 **PROFIL PENGGUNA ALTOCASH**\n"
        f"💰 **Saldo Anda:** **{format_rupiah(db_data['saldo'])}**\n"
        f"👑 **Level VIP:** **VIP {vip_level}** ({VIP_MODIFIERS.get(vip_level, 1)}x Bonus)\n" 
        f"📅 **Tgl. Gabung:** {db_data['tgl_gabung'].strftime('%d %B %Y')}\n"
    )
    await update.message.reply_text(pesan_profil, parse_mode=ParseMode.MARKDOWN, reply_markup=markup_upgrade_vip)

async def show_bonus_menu(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    pesan_bonus = "Anda berada di menu Bonus. Pilih aksi di bawah:"
    if query:
        await query.answer()
        await query.edit_message_text(pesan_bonus, reply_markup=markup_bonus)
    else:
        await update.message.reply_text(pesan_bonus, reply_markup=markup_bonus)

async def claim_daily_bonus(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    user_id = query.from_user.id
    current_date = datetime.date.today()
    
    user_data = await get_user_profile_data(user_id)
    last_claim_date = user_data.get('last_claim_date')
    current_saldo = user_data['saldo']
    
    if last_claim_date == current_date:
        pesan = f"⚠️ Maaf, Anda sudah mengklaim bonus harian hari ini."
    else:
        new_saldo = current_saldo + DAILY_BONUS
        await update_user_saldo_and_claim_date(user_id, new_saldo, current_date)
        await insert_pending_transaction(user_id, 'BONUS_DAILY', DAILY_BONUS, 'Klaim Bonus Harian', 'APPROVED')

        pesan = (
            f"🎉 Selamat!\n"
            f"Bonus Harian **{format_rupiah(DAILY_BONUS)}** telah ditambahkan.\n"
            f"Saldo Anda sekarang: **{format_rupiah(new_saldo)}**"
        )
        
    await query.edit_message_text(pesan, parse_mode=ParseMode.MARKDOWN, reply_markup=markup_bonus)

async def share_referral_link(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    user_id = query.from_user.id
    
    bot_info = await context.bot.get_me()
    bot_username = bot_info.username
    referral_link = f"https://t.me/{bot_username}?start=ref_{user_id}"
    
    pesan = (
        f"🔗 **LINK REFERRAL ANDA** 🔗\n\n"
        f"Bagikan link ini ke teman Anda:\n"
        f"`{referral_link}`\n\n"
        f"Anda akan mendapatkan **{format_rupiah(BONUS_REFERRAL_AMOUNT)}** untuk setiap teman yang mendaftar dan menyelesaikan tugas pertamanya!"
    )
    
    await query.edit_message_text(pesan, parse_mode=ParseMode.MARKDOWN, reply_markup=markup_bonus)

# ----------------------------------------------------
# ⭐ HANDLER UPGRADE VIP
# ----------------------------------------------------

async def start_vip_upgrade(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    await query.answer()
    user_id = query.from_user.id
    
    user_data = await get_user_profile_data(user_id)
    current_vip = user_data['vip_level']
    current_saldo = user_data['saldo']
    
    if current_vip == 3:
        await query.edit_message_text("🎉 Anda sudah berada di level VIP tertinggi (VIP 3).", reply_markup=markup_upgrade_vip)
        return ConversationHandler.END

    keyboard_vip = []
    pesan = f"👑 **UPGRADE LEVEL VIP**\nLevel VIP Anda saat ini: **VIP {current_vip}**\nSaldo Anda: **{format_rupiah(current_saldo)}**\n\n"
    
    for level, cost in VIP_UPGRADE_COST.items():
        if level > current_vip:
            cost_formatted = format_rupiah(cost)
            pesan += f"**VIP {level}** ({VIP_MODIFIERS[level]}x Bonus): Biaya **{cost_formatted}**\n"
            keyboard_vip.append(InlineKeyboardButton(f"Upgrade ke VIP {level} ({cost_formatted})", callback_data=f'SELECT_VIP_{level}'))
    
    keyboard_vip = [keyboard_vip[i:i + 1] for i in range(0, len(keyboard_vip))]
    keyboard_vip.append([InlineKeyboardButton("<< Batal Upgrade", callback_data='BATAL_VIP_UPGRADE')])
    
    pesan += "\nSilakan pilih level VIP yang ingin Anda tuju:"

    await query.edit_message_text(pesan, parse_mode=ParseMode.MARKDOWN, reply_markup=InlineKeyboardMarkup(keyboard_vip))
    return PILIH_VIP_LEVEL

async def confirm_vip_upgrade(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    await query.answer()
    user_id = query.from_user.id
    
    selected_level = int(query.data.split('_')[-1])
    cost_to_pay = VIP_UPGRADE_COST.get(selected_level)
    
    user_data = await get_user_profile_data(user_id)
    current_saldo = user_data['saldo']
    
    if current_saldo >= cost_to_pay:
        new_saldo = current_saldo - cost_to_pay
        await update_user_vip_level(user_id, selected_level, cost_to_pay, new_saldo)
        
        pesan_sukses = (
            f"✅ **Upgrade Sukses!** 🎉\n"
            f"Anda berhasil upgrade ke **VIP {selected_level}**.\n"
            f"Saldo Tersisa: **{format_rupiah(new_saldo)}**"
        )
        await query.edit_message_text(pesan_sukses, parse_mode=ParseMode.MARKDOWN, reply_markup=markup_menu_utama)
        return ConversationHandler.END
        
    else:
        kekurangan = cost_to_pay - current_saldo
        pesan_kurang = (
            f"⚠️ **Saldo Tidak Cukup!**\n"
            f"Anda kekurangan: **{format_rupiah(kekurangan)}**\n\n"
            "Silakan lakukan Topup terlebih dahulu."
        )
        
        keyboard_topup_link = InlineKeyboardMarkup([
            [InlineKeyboardButton("💳 Topup Sekarang", callback_data='SALDO_TOPUP')], 
            [InlineKeyboardButton("<< Batal Upgrade", callback_data='BATAL_VIP_UPGRADE')]
        ])
        await query.edit_message_text(pesan_kurang, parse_mode=ParseMode.MARKDOWN, reply_markup=keyboard_topup_link)
        return ConversationHandler.END 

async def cancel_vip_upgrade(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    await query.answer("Upgrade dibatalkan.")
    await query.edit_message_text("Upgrade VIP dibatalkan. Kembali ke Menu Utama.", reply_markup=markup_menu_utama)
    return ConversationHandler.END

# ----------------------------------------------------
# 💳 CONVERSATION HANDLER: TOPUP SALDO (AUTO-APPROVE)
# ----------------------------------------------------

async def start_topup(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    # Memastikan handler ini bisa dipanggil dari CallbackQuery
    if update.callback_query:
        await update.callback_query.answer()
        chat_id = update.callback_query.message.chat_id
    else:
        chat_id = update.message.chat_id
        
    await context.bot.send_message(chat_id, 
        f"💰 **MEMULAI TOPUP**\n\nMasukkan **nominal Topup** Anda (Minimal {format_rupiah(MIN_TOPUP_NOMINAL)}). Contoh: 50000", 
        parse_mode=ParseMode.MARKDOWN
    )
    return NOMINAL

async def input_nominal_topup(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    try:
        nominal = int(update.message.text.replace('.', '').replace(',', ''))
        if nominal < MIN_TOPUP_NOMINAL:
            await update.message.reply_text(f"⚠️ Nominal Topup minimal adalah {format_rupiah(MIN_TOPUP_NOMINAL)}. Coba lagi.")
            return NOMINAL
        
        context.user_data['topup_transfer_nominal'] = nominal
        
        keyboard_metode = [[InlineKeyboardButton(f"{v['nama']}", callback_data=f"METODE_{k}")] for k, v in PAYMENT_METHODS.items()]
        await update.message.reply_text("✅ Nominal diterima. Pilih metode pembayaran:", reply_markup=InlineKeyboardMarkup(keyboard_metode))
        return METODE

    except ValueError:
        await update.message.reply_text("⚠️ Nominal harus berupa angka yang valid. Coba lagi.")
        return NOMINAL

async def select_metode_topup(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    await query.answer()
    
    metode_key = query.data.split('_')[-1]
    metode = PAYMENT_METHODS.get(metode_key)
    
    if not metode:
        await query.edit_message_text("Metode tidak valid. Ulangi proses Topup.", reply_markup=markup_menu_utama)
        return ConversationHandler.END

    context.user_data['topup_metode'] = metode_key
    
    pesan_detail = (
        f"Anda memilih **{metode['nama']}**.\n\n"
        f"Silakan transfer **{format_rupiah(context.user_data['topup_transfer_nominal'])}** ke:\n"
        f"**Nomor/ID:** `{metode['nomor']}`\n\n"
        "Setelah transfer, balas pesan ini dengan **nama bank/e-wallet pengirim** dan **nama lengkap Anda**."
        "\nContoh: *DANA, DANI SAPUTRA* atau *BRI, VINA NINGSIH*"
    )
    
    await query.edit_message_text(pesan_detail, parse_mode=ParseMode.MARKDOWN)
    return DETAIL_TRANSFER

async def input_detail_transfer_topup(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    try:
        details = update.message.text.split(',')
        if len(details) < 2:
            raise ValueError("Format salah")
            
        context.user_data['bank_pengirim'] = details[0].strip()
        context.user_data['nama_pengirim'] = details[1].strip()
        
        await update.message.reply_text("Terakhir, kirimkan **FOTO atau SCREENSHOOT bukti transfer** Anda.")
        return BUKTI_TRANSFER

    except Exception:
        await update.message.reply_text("⚠️ Format salah. Pastikan formatnya adalah: *[Nama Bank/E-Wallet], [Nama Lengkap Anda]*. Coba lagi.")
        return DETAIL_TRANSFER

async def receive_bukti_topup(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Menerima bukti transfer, mencatat SCHEDULED, dan menjadwalkan persetujuan otomatis."""
    
    if not update.message.photo:
        await update.message.reply_text("⚠️ Mohon kirimkan bukti transfer dalam bentuk FOTO atau SCREENSHOOT.", parse_mode=ParseMode.MARKDOWN)
        return BUKTI_TRANSFER 
    
    user_id = update.effective_user.id
    photo_file_id = update.message.photo[-1].file_id 
    nominal = context.user_data['topup_transfer_nominal']
    
    topup_data = {
        'metode': context.user_data['topup_metode'].upper(),
        'detail_pengirim': f"{context.user_data.get('bank_pengirim')}, {context.user_data.get('nama_pengirim')}",
        'bukti_file_id': photo_file_id,
    }
    
    # 1. Masukkan transaksi dengan status SCHEDULED
    tx_id = await insert_pending_transaction(
        user_id, 
        'TOPUP', 
        nominal, 
        f"Topup {topup_data['metode']} (Auto-Scheduled)",
        'SCHEDULED', 
        topup_data
    )

    if tx_id == 0:
        await update.message.reply_text("❌ Gagal mencatat transaksi ke database. Silakan coba lagi atau hubungi support.")
        context.user_data.clear()
        return ConversationHandler.END

    # 2. Jadwalkan Job untuk Persetujuan Otomatis (10 Menit)
    job_data = {'user_id': user_id, 'tx_id': tx_id, 'amount': nominal}
    context.application.job_queue.run_once(
        approve_topup_job, 
        AUTO_APPROVE_DELAY, 
        data=job_data, 
        name=f"auto_approve_{tx_id}"
    )

    context.user_data.clear()
    
    # 3. Kirim Pesan Konfirmasi ke Pengguna
    pesan_akhir = (
        "Terima kasih, **Permintaan Topup Anda Telah Diterima**! 🙏\n"
        f"ID Transaksi: `{tx_id}`\n"
        f"Nominal: **{format_rupiah(nominal)}**\n\n"
        "Dana akan masuk ke saldo Anda dalam **maksimal 10 menit** (Auto-Approve). Kami akan memberitahu Anda setelah saldo berhasil ditambahkan."
    )

    await update.message.reply_text(pesan_akhir, parse_mode=ParseMode.MARKDOWN, reply_markup=markup_menu_utama)
    return ConversationHandler.END 

async def cancel_conv_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Fallback untuk membatalkan Conversation Handler."""
    await update.message.reply_text("❌ Proses dibatalkan. Kembali ke Menu Utama.", reply_markup=markup_menu_utama)
    context.user_data.clear()
    return ConversationHandler.END

# ----------------------------------------------------
# 🚀 SETUP BOT UTAMA
# ----------------------------------------------------

def main():
    application = Application.builder().token(TOKEN).build()
    
    # HANDLERS COMMAND & TEKS
    application.add_handler(CommandHandler("start", start))
    application.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_menu_click))

    # HANDLERS CALLBACK QUERY (NAVIGASI & BONUS)
    application.add_handler(CallbackQueryHandler(navigate_to_main_menu, pattern='^MENU_UTAMA$'))
    application.add_handler(CallbackQueryHandler(show_saldo_menu, pattern='^SALDO_MENU$'))
    application.add_handler(CallbackQueryHandler(show_bonus_menu, pattern='^BONUS_MENU$'))
    application.add_handler(CallbackQueryHandler(claim_daily_bonus, pattern='^BONUS_CLAIM$'))
    application.add_handler(CallbackQueryHandler(share_referral_link, pattern='^BONUS_REFERRAL$'))

    # CONVERSATION HANDLER: TOPUP SALDO
    topup_conv_handler = ConversationHandler(
        entry_points=[CallbackQueryHandler(start_topup, pattern='^SALDO_TOPUP$')],
        states={
            NOMINAL: [MessageHandler(filters.TEXT & ~filters.COMMAND, input_nominal_topup)],
            METODE: [CallbackQueryHandler(select_metode_topup, pattern='^METODE_')],
            DETAIL_TRANSFER: [MessageHandler(filters.TEXT & ~filters.COMMAND, input_detail_transfer_topup)],
            BUKTI_TRANSFER: [MessageHandler(filters.PHOTO & ~filters.COMMAND, receive_bukti_topup)],
        },
        fallbacks=[CommandHandler("batal", cancel_conv_handler)],
        per_user=True 
    )
    application.add_handler(topup_conv_handler)
    
    # CONVERSATION HANDLER: UPGRADE VIP
    vip_conv_handler = ConversationHandler(
        entry_points=[CallbackQueryHandler(start_vip_upgrade, pattern='^VIP_UPGRADE$')],
        states={
            PILIH_VIP_LEVEL: [
                CallbackQueryHandler(confirm_vip_upgrade, pattern='^SELECT_VIP_'),
                CallbackQueryHandler(cancel_vip_upgrade, pattern='^BATAL_VIP_UPGRADE$')
            ],
        },
        fallbacks=[CommandHandler("batal", cancel_conv_handler)],
        per_user=True 
    )
    application.add_handler(vip_conv_handler)

    logger.info("Bot ALTOCASH sedang berjalan...")
    application.run_polling(poll_interval=1.0)

if __name__ == '__main__':
    main()
