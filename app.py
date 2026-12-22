
import base64
import os
import re
import io
import hashlib
import sqlite3
from sqlalchemy import create_engine, text
from datetime import datetime

import pandas as pd
import streamlit as st
import zipfile
import csv
import html
# ======================================================
# APP CONFIG
# ======================================================

st.set_page_config(
    page_title="Differences Portal Inter Cars",
    page_icon="📦",
    layout="wide",
    initial_sidebar_state="collapsed"
)


# ======================================================
# FILES / CONSTANTS
# ======================================================

MASTER_DB_FILE = "master_database.csv"

# Основен CSV backup на таблицата Разлики
DIFFERENCES_DB_FILE = "differences_database.csv"

# Допълнителен авариен CSV backup
DIFFERENCES_BACKUP_FILE = "differences_database_backup.csv"

# SQLite база
DB_FILE = "differences.db"

# ======================================================
# POSTGRESQL
# ======================================================

@st.cache_resource
def get_engine():
    return create_engine(
        st.secrets["DATABASE_URL"],
        pool_pre_ping=True
    )
    
MASTER_REQUIRED_COLUMNS = [
    "Доставчик",
    "Vendor No",
    "Вътрешен номер",
    "Активен номер",
    "Ref. Number SUPPLIER",
    "Price",
]

DIFFERENCES_COLUMNS = [
    "Склад за дост.",
    "Доставчик",
    "Vendor No",
    "Начин на подаване",
    "Номер прием",
    "Вътрешен номер",
    "Активен номер",
    "Delivery No",
    "Invoice No",
    "Invoice Date",
    "Ref. Number SUPPLIER",
    "Price",
    "QTY",
    "Received QTY",
    "Difference",
    "Diff Status",
    "Стойност тотал от Нави",
    "Дата на подаване",
    "СТАТУС - Попълва се от централата!",
    "№ документа за разлики",
    "Дата на обработка на докумнет",
    "Намерени БРОЙКИ (след подаването им)",
    "Подадена информация към дост. за намерени бройки след подаването им (ДАТА)",
    "Receipt Date",
    "Brand",
    "PM Responsible",
    "Допълнителен коментар",
    "Доставка №",
]

# Празни визуални колони за Excel-подобно подреждане.
# Не участват в PostgreSQL, импорт или изчисления.
DISPLAY_SPACERS = {"Ref. Number SUPPLIER": "Празна L", "Стойност тотал от Нави": "Празна S"}
def with_display_spacers(df):
    df = df.copy()
    for preceding, spacer in DISPLAY_SPACERS.items():
        if preceding in df.columns and spacer not in df.columns:
            df.insert(df.columns.get_loc(preceding) + 1, spacer, "")
    return df

def without_display_spacers(df):
    return df.drop(columns=list(DISPLAY_SPACERS.values()), errors="ignore")

STATUS_OPTIONS = [
    "",
    "Нова",
    "Подадена",
    "Разлика под 50лв.",
    "Получено КИ",
    "Получено ДИ/фактура",
    "Изтекъл срок за подаване",
    "МАСЛА - обработва се от РМ",
    "За доуточняване",
    "одобрена от доставчика, чака документ",
    "Отказани",
    "Анулирана",
    "За връщане или върнато",
]

# ======================================================
# POSTGRESQL TABLE STRUCTURE
# ======================================================

def quote_postgres_identifier(name):
    return '"' + str(name).replace('"', '""') + '"'


def ensure_postgres_table():

    engine = get_engine()

    with engine.begin() as conn:

        # Създава таблицата, ако още не съществува.
        conn.execute(
            text("""
                CREATE TABLE IF NOT EXISTS differences (
                    id BIGSERIAL PRIMARY KEY
                )
            """)
        )

        # Проверява кои колони вече съществуват.
        existing_columns_result = conn.execute(
            text("""
                SELECT column_name
                FROM information_schema.columns
                WHERE table_schema = 'public'
                  AND table_name = 'differences'
            """)
        )

        existing_columns = {
            row[0]
            for row in existing_columns_result
        }

        # Добавя всяка липсваща колона.
        for column_name in DIFFERENCES_COLUMNS:
            if column_name in existing_columns:
                continue
            quoted_column = quote_postgres_identifier(column_name)
            conn.execute(text(
                f"ALTER TABLE differences ADD COLUMN IF NOT EXISTS {quoted_column} TEXT"
            ))


ensure_postgres_table()

# Празнични ефекти: отделна таблица в съществуващия PostgreSQL.
DIFF_HOLIDAYS={
    "off":"🚫 Изключени", "snow":"❄️ Коледа: снежинки",
    "march":"🔴⚪ Март: мартеници", "liberation":"🇧🇬 3 март: трибагреник",
    "easter":"🐰🌼🧺🐥🥚 Великден",
}

@st.cache_data(ttl=30, show_spinner=False)
def read_difference_holiday_setting():
    with get_engine().connect() as conn:
        effect = conn.execute(text("SELECT effect FROM difference_holiday_settings WHERE id=1")).scalar()
    return effect if effect in DIFF_HOLIDAYS else "off"

def difference_holiday_setting(new_effect=None):
    if new_effect is None:
        try:
            return read_difference_holiday_setting()
        except Exception:
            with get_engine().begin() as conn:
                conn.execute(text("""CREATE TABLE IF NOT EXISTS difference_holiday_settings (
                    id SMALLINT PRIMARY KEY, effect VARCHAR(20) NOT NULL DEFAULT 'off',
                    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW())"""))
                conn.execute(text("INSERT INTO difference_holiday_settings(id,effect) VALUES(1,'off') ON CONFLICT(id) DO NOTHING"))
            read_difference_holiday_setting.clear()
            return read_difference_holiday_setting()
    if new_effect not in DIFF_HOLIDAYS:
        raise ValueError("Невалиден празничен ефект")
    with get_engine().begin() as conn:
        conn.execute(text("UPDATE difference_holiday_settings SET effect=:effect,updated_at=NOW() WHERE id=1"), {"effect":new_effect})
    read_difference_holiday_setting.clear()
    return new_effect

def difference_holiday_animation(effect):
    symbols={"snow":["❄️"],"march":["🔴","⚪"],"liberation":["🇧🇬"],
             "easter":["🐰","🌼","🧺","🐥","🥚"]}
    if effect not in symbols:
        return
    items=[]
    for i in range(18):
        symbol=symbols[effect][i%len(symbols[effect])]
        x=(i*47+11+i*i*7)%96
        delay=(i*11%31)/10
        duration=5.5+(i*13%24)/10
        size=18+(i*7%17)
        drift=(-1 if i%2 else 1)*(15+(i*17%58))
        items.append(f'<span style="--x:{x}%;--delay:{delay}s;--duration:{duration}s;--size:{size}px;--drift:{drift}px">{html.escape(symbol)}</span>')
    st.markdown("""<style>
    .difference-holiday{position:fixed;inset:0;overflow:hidden;pointer-events:none;z-index:9999;animation:dh-hide 0s linear 20s forwards}
    .difference-holiday span{position:absolute;display:block;top:-10vh;left:var(--x);width:max-content;white-space:nowrap;font-size:var(--size);opacity:0;animation:dh-fall var(--duration) linear var(--delay) 2 both}
    @keyframes dh-fall{0%{transform:translate(0,-5vh) rotate(0);opacity:0}15%{opacity:.9}80%{opacity:.85}100%{transform:translate(var(--drift),112vh) rotate(180deg);opacity:0}}
    @keyframes dh-hide{to{visibility:hidden}}
    @media(prefers-reduced-motion:reduce){.difference-holiday{display:none!important}}
    </style>""",unsafe_allow_html=True)
    st.markdown('<div class="difference-holiday" aria-hidden="true">'+''.join(items)+'</div>',unsafe_allow_html=True)

# ======================================================
# CSS + BACKGROUND
# ======================================================

@st.cache_data(show_spinner=False)
def get_base64_image(file_path):

    with open(file_path, "rb") as image_file:
        encoded = base64.b64encode(
            image_file.read()
        ).decode()

    return encoded


bg_image = get_base64_image("background.webp")

st.markdown(
    f"""
<style>

/* ===========================
   BACKGROUND
   =========================== */

.stApp {{
    background-image: url("data:image/webp;base64,{bg_image}");
    background-size: cover;
    background-position: center;
    background-repeat: no-repeat;
    background-attachment: fixed;
}}

.stApp::before {{
    content: "";
    position: fixed;
    inset: 0;
    background: rgba(0,0,0,0.50);
    pointer-events: none;
    z-index: 0;
}}

.block-container {{
    position: relative;
    z-index: 1;

    padding-top: 0.8rem;
    padding-left: 1.8rem;
    padding-right: 1.8rem;
    max-width: 100%;
}}

[data-testid="stHeader"] {{
    background: rgba(255,255,255,0);
}}

.portal-header {{
    width: 100%;
    border-bottom: 4px solid #111;
    padding-bottom: 18px;
    margin-bottom: 18px;
}}

.logo-box {{
    border: 3px solid #111;
    height: 86px;
    display: flex;
    align-items: center;
    justify-content: center;
    font-weight: 800;
    font-size: 18px;
    background: rgba(255,255,255,0.92);
}}

.title-box {{

    width: 100%;

    border: 4px solid #111;

    height: 86px;

    display: flex;
    align-items: center;
    justify-content: center;

    font-weight: 900;
    font-size: 34px;

    letter-spacing: 2px;

    color: #6b0000;

    background: linear-gradient(
        180deg,
        rgba(255,255,255,0.75) 0%,
        rgba(220,220,220,0.65) 50%,
        rgba(180,180,180,0.55) 100%
    );

    backdrop-filter: blur(12px);
    -webkit-backdrop-filter: blur(12px);

    box-shadow:
        inset 0 1px 0 rgba(255,255,255,0.8),
        inset 0 -1px 0 rgba(0,0,0,0.12);

    text-shadow:
        0 1px 1px rgba(255,255,255,0.3);
}}
.menu-wrapper {{
    border: 4px solid #111;
    padding: 18px;
    margin-bottom: 22px;
    background: rgba(255,255,255,0.92);
}}

.stButton > button, a[data-testid="stLinkButton"] {{
    width: 100%;
    min-height: 60px;
    border: 3px solid #111;
    border-radius: 0px;
    background: rgba(255,255,255,0.94);
    color: #111111;
    font-weight: 900;
    font-size: 16px;
}}

.stButton > button:hover, a[data-testid="stLinkButton"]:hover {{
    border: 3px solid #ff4b4b;
    color: #ff4b4b;
    background: #fff7f7;
}}

.info-box {{
    border-left: 6px solid #111;
    background: rgba(255,255,255,0.88);
    padding: 14px 18px;
    margin-bottom: 16px;
}}

.section-title {{
    font-size: 26px;
    font-weight: 900;
    margin-top: 10px;
    margin-bottom: 10px;
}}

.small-muted {{
    color: #444;
    font-size: 13px;
}}

hr {{
    margin-top: 12px;
    margin-bottom: 16px;
}}

</style>
""",
    unsafe_allow_html=True
)
# ======================================================
# LOGIN SCREEN
# ======================================================

if "logged_in" not in st.session_state:
    st.session_state.logged_in = False
    

if not st.session_state.logged_in:

    st.markdown("<br><br>", unsafe_allow_html=True)

    left, center, right = st.columns([2, 1.2, 2])

    with center:

        st.markdown(
            """
            <div style="
                background: rgba(255,255,255,0.92);
                padding: 25px;
                border: 3px solid #111;
                text-align: center;
                margin-top: 50px;
            ">
                <h1 style="
                    color:#6b0000;
                    margin-bottom:10px;
                ">
                    DIFFERENCES PORTAL
                </h1>

                
            </div>
            """,
            unsafe_allow_html=True
        )

        st.write("")

        with st.form("differences_login_form"):
            username = st.text_input(
                "User Name",
                key="login_username"
            )
            password = st.text_input(
                "Password",
                type="password",
                key="login_password"
            )
            login_pressed = st.form_submit_button(
                "🔐 ВХОД",
                use_container_width=True
            )

        if login_pressed:
            if (
                username.strip().lower() == "differences"
                and password == "differences2026"
            ):
                st.session_state.logged_in = True
                st.rerun()
            else:
                st.error(
                    "Грешен потребител или парола."
                )

    st.stop()
# Празничният ефект се визуализира само след съществуващия вход.
try:
    difference_holiday_animation(difference_holiday_setting())
except Exception:
    pass

# ======================================================
# HELPERS
# ======================================================

def clean_text(value):
    if pd.isna(value):
        return ""

    if isinstance(value, float):
        if value.is_integer():
            return str(int(value))
        return str(value).strip()

    if isinstance(value, int):
        return str(value)

    value = str(value)
    value = value.replace("\n", " ").replace("\r", " ")
    value = re.sub(r"\s+", " ", value)
    return value.strip()


def receipt_date_only(value):
    """Remove time only from recognized Receipt Date values."""
    original = clean_text(value)
    if not original:
        return original
    match = re.fullmatch(r"(\d{1,2})\.(\d{1,2})\.(\d{4})(?:\s+\d{1,2}:\d{2}(?::\d{2}(?:\.\d+)?)?)?", original)
    if match:
        try:
            return datetime(int(match.group(3)), int(match.group(2)), int(match.group(1))).strftime("%d.%m.%Y")
        except ValueError:
            return original
    parsed = pd.to_datetime(original, errors="coerce", dayfirst=True)
    return parsed.strftime("%d.%m.%Y") if pd.notna(parsed) else original

def normalize_key(value):
    value = clean_text(value)
    value = value.upper()
    value = value.replace(" ", "")
    value = value.replace(".", "")
    value = value.replace("-", "")
    value = value.replace("/", "")
    return value


def normalize_columns(df):
    df = df.copy()
    df.columns = [clean_text(c) for c in df.columns]
    return df


def clean_dataframe_as_text(df):
    df = df.copy()
    for col in df.columns:
        df[col] = df[col].map(clean_text)
    return df
# ======================================================
# SQLITE
# ======================================================

def get_connection():
    conn = sqlite3.connect(
        DB_FILE,
        timeout=30,
        check_same_thread=False
    )

    try:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA busy_timeout=30000")
    except Exception:
        pass

    return conn


def ensure_differences_table(conn):
    cursor = conn.cursor()

    columns_sql = ", ".join(
        [f'"{col}" TEXT' for col in DIFFERENCES_COLUMNS]
    )

    cursor.execute(
        f"""
        CREATE TABLE IF NOT EXISTS differences (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            {columns_sql}
        )
        """
    )

    conn.commit()

    table_info = pd.read_sql(
        "PRAGMA table_info(differences)",
        conn
    )

    existing_columns = table_info["name"].tolist()

    for col in DIFFERENCES_COLUMNS:
        if col not in existing_columns:
            cursor.execute(
                f'ALTER TABLE differences ADD COLUMN "{col}" TEXT'
            )

    conn.commit()


def prepare_differences_dataframe(df, keep_id=True):
    if df is None:
        df = pd.DataFrame(columns=DIFFERENCES_COLUMNS)

    df = df.copy()
    df = df.loc[:, ~df.columns.duplicated()].copy()
    df = df.fillna("")

    for col in DIFFERENCES_COLUMNS:
        if col not in df.columns:
            df[col] = ""

    if keep_id and "id" in df.columns:
        df = df[["id"] + DIFFERENCES_COLUMNS]
    else:
        df = df[DIFFERENCES_COLUMNS]

    df = clean_dataframe_as_text(df)

    return df


# Минимален безопасен брой редове
MIN_SAFE_ROWS = 20

def write_differences_csv_backups(df):

    if df is None or len(df) < MIN_SAFE_ROWS:
        st.error(
            f"🚨 Блокиран backup! Опит за запис на само {len(df) if df is not None else 0} реда."
        )
        return

    backup_df = prepare_differences_dataframe(
        df,
        keep_id=True
    )

    backup_df.to_csv(
        DIFFERENCES_DB_FILE,
        index=False,
        encoding="utf-8-sig"
    )

    backup_df.to_csv(
        DIFFERENCES_BACKUP_FILE,
        index=False,
        encoding="utf-8-sig"
    )


def read_differences_csv_backup():
    backup_sources = [
        DIFFERENCES_DB_FILE,
        DIFFERENCES_BACKUP_FILE
    ]

    best_df = pd.DataFrame(columns=DIFFERENCES_COLUMNS)

    for file in backup_sources:
        if not os.path.exists(file):
            continue

        try:
            df = pd.read_csv(
                file,
                dtype=str,
                keep_default_na=False,
                encoding="utf-8-sig"
            )

            df = prepare_differences_dataframe(
                df,
                keep_id=True
            )

            if len(df) >= len(best_df):
                best_df = df.copy()

        except Exception:
            continue

    return best_df


def restore_sqlite_from_dataframe(df):
    if df is None:
        return

    restore_df = prepare_differences_dataframe(
        df,
        keep_id=False
    )

    conn = get_connection()

    try:
        conn.execute("DROP TABLE IF EXISTS differences")
        ensure_differences_table(conn)

        if not restore_df.empty:
            restore_df.to_sql(
                "differences",
                conn,
                if_exists="append",
                index=False
            )

        conn.commit()

    finally:
        conn.close()


@st.cache_data
def load_cross_reference_lookup():

    cross_lookup = {}

    csv_files = [
        "cross_ref_1.zip",
        "cross_ref_2.zip",
        "cross_ref_3.zip"
    ]

    for file in csv_files:

        if not os.path.exists(file):
            continue

        try:
            df = pd.read_csv(
                file,
                dtype=str,
                keep_default_na=False,
                encoding="utf-8-sig",
                usecols=lambda column: column in ("Item No.", "Cross-Reference No."),
            )

        except Exception:
            continue

        if "Item No." not in df.columns:
            continue

        if "Cross-Reference No." not in df.columns:
            continue

        # Само нужните две колони вече са прочетени от архива.

        df["Item No."] = df["Item No."].map(normalize_key)

        df["Cross-Reference No."] = (
            df["Cross-Reference No."].map(clean_text)
        )

        df = df[
            (df["Item No."].astype(str).str.strip() != "") &
            (df["Cross-Reference No."].astype(str).str.strip() != "")
        ]

        cross_lookup.update(
            dict(
                zip(
                    df["Item No."],
                    df["Cross-Reference No."]
                )
            )
        )


    return cross_lookup


# ======================================================
# ADMIN: fill only missing supplier references in existing claims
# ======================================================
def refresh_missing_cross_references():
    # Read fresh files on every click, independent of Streamlit's lookup cache.
    # Prefer deployed ZIP; accept a plain CSV when no ZIP exists.
    lookup = {}
    ambiguous = set()
    files_used = []
    for number in (1, 2, 3):
        zip_path = f"cross_ref_{number}.zip"
        csv_path = f"cross_ref_{number}.csv"
        path = zip_path if os.path.isfile(zip_path) else csv_path
        if not os.path.isfile(path):
            continue
        try:
            with (zipfile.ZipFile(path) if path.endswith(".zip") else open(path, "rb")) as source:
                if path.endswith(".zip"):
                    members = [n for n in source.namelist() if n.lower().endswith(".csv") and not n.endswith("/")]
                    if len(members) != 1:
                        raise ValueError(f"Expected one CSV in {path}; found {len(members)}")
                    data = source.open(members[0])
                else:
                    data = source
                # Stream rows to avoid loading three large cross-reference files at once.
                import io as _io
                reader = csv.DictReader(_io.TextIOWrapper(data, encoding="utf-8-sig", newline=""))
                required = {"Item No.", "Cross-Reference No.", "Cross-Reference Type No."}
                if not required.issubset(reader.fieldnames or []):
                    raise ValueError(f"Missing columns in {path}")
                for row in reader:
                    item = normalize_key(row.get("Item No.", ""))
                    vendor = clean_text(row.get("Cross-Reference Type No.", "")).upper()
                    ref = clean_text(row.get("Cross-Reference No.", ""))
                    if not item or not vendor or not ref:
                        continue
                    key = (item, vendor)
                    if key in ambiguous:
                        continue
                    if key in lookup and lookup[key] != ref:
                        ambiguous.add(key)
                        del lookup[key]
                    else:
                        lookup[key] = ref
            files_used.append(path)
        except Exception as exc:
            raise RuntimeError(f"Неуспешно прочитане на {path}: {exc}") from exc
    if not files_used:
        raise RuntimeError("Не са намерени cross_ref_1/2/3 ZIP или CSV файлове.")

    changed = 0
    skipped = 0
    with get_engine().begin() as conn:
        # Lock eligible rows during this update. Existing nonblank references are immutable.
        candidates = conn.execute(text('''
            SELECT id, "Вътрешен номер", "Vendor No"
            FROM differences
            WHERE "Ref. Number SUPPLIER" IS NULL
               OR BTRIM("Ref. Number SUPPLIER") = ''
            FOR UPDATE
        ''')).fetchall()
        update_sql = text('''
            UPDATE differences SET "Ref. Number SUPPLIER" = :ref
            WHERE id = :id AND ("Ref. Number SUPPLIER" IS NULL
                                OR BTRIM("Ref. Number SUPPLIER") = '')
        ''')
        for row_id, item, vendor in candidates:
            key = (normalize_key(item), clean_text(vendor).upper())
            ref = lookup.get(key)
            if ref:
                changed += conn.execute(update_sql, {"ref": ref, "id": row_id}).rowcount
            else:
                skipped += 1
    load_differences_database.clear()
    load_cross_reference_lookup.clear()
    st.session_state.differences_df = load_differences_database()
    return changed, skipped, len(ambiguous), files_used


# ======================================================
# PRICE LOOKUP
# ======================================================

@st.cache_data
def load_price_lookup():
    price_lookup = {}

    price_sources = [
        "price.zip",
        "price.csv",
        "Current_Prices.csv",
        "Item No_,Current Purchase Price.txt",
        "Current_Prices1.txt",
    ]

    def add_price_row(item_no, price):
        item_no = normalize_key(item_no)
        price = clean_text(price)

        if item_no != "" and price != "":
            price_lookup[item_no] = price

    def parse_price_line(line):
        line = clean_text(line)

        if line == "":
            return

        # Пропускаме header, ако има такъв
        lower_line = line.lower()
        if "item no" in lower_line and "current purchase price" in lower_line:
            return

        # Основен формат:
        # "G0W88Z","46,45"
        try:
            reader = csv.reader([line], delimiter=",", quotechar='"')
            parts = next(reader)

            if len(parts) >= 2:
                item_no = parts[0]
                price = parts[1]
                add_price_row(item_no, price)
                return
        except Exception:
            pass

        # Backup логика, ако csv.reader не успее
        if '","' in line:
            parts = line.split('","', 1)
            if len(parts) == 2:
                item_no = parts[0].replace('"', "")
                price = parts[1].replace('"', "")
                add_price_row(item_no, price)
                return

    try:
        used_source = ""

        # 1) Първо търсим ZIP
        for file in price_sources:
            if not os.path.exists(file):
                continue

            if file.lower().endswith(".zip"):
                used_source = file

                with zipfile.ZipFile(file, "r") as z:
                    inner_files = [
                        name for name in z.namelist()
                        if not name.endswith("/")
                        and (
                            name.lower().endswith(".csv")
                            or name.lower().endswith(".txt")
                        )
                    ]

                    if not inner_files:
                        continue

                    # Взимаме първия CSV/TXT файл вътре в ZIP-а
                    inner_file = inner_files[0]

                    with z.open(inner_file) as f:
                        for raw_line in f:
                            try:
                                line = raw_line.decode("utf-8-sig")
                            except Exception:
                                try:
                                    line = raw_line.decode("cp1251")
                                except Exception:
                                    line = raw_line.decode("latin1", errors="ignore")

                            parse_price_line(line)

                break

        # 2) Ако няма ZIP или не е напълнил lookup, пробваме директни файлове
        if not price_lookup:
            for file in price_sources:
                if not os.path.exists(file):
                    continue

                if file.lower().endswith(".zip"):
                    continue

                used_source = file

                try:
                    with open(file, "r", encoding="utf-8-sig", errors="ignore") as f:
                        for line in f:
                            parse_price_line(line)
                except Exception:
                    with open(file, "r", encoding="cp1251", errors="ignore") as f:
                        for line in f:
                            parse_price_line(line)

                if price_lookup:
                    break


    except Exception as e:
        st.error(f"PRICE ERROR: {e}")

    return price_lookup


def get_excel_files():

    files = []

    for file in os.listdir("."):

        if file.startswith("~$"):
            continue

        if file.lower().endswith(".xlsx"):
            files.append(file)

    return files


def find_sheet_with_columns(excel_file, required_columns):

    try:
        xls = pd.ExcelFile(
            excel_file,
            engine="openpyxl"
        )

    except Exception:
        return None, None

    for sheet in xls.sheet_names:

        try:
            df = pd.read_excel(
                excel_file,
                sheet_name=sheet,
                dtype=object,
                engine="openpyxl"
            )

            df = normalize_columns(df)

            if all(col in df.columns for col in required_columns):
                return sheet, df

        except Exception:
            continue

    return None, None
def build_master_database_from_excels():
    all_master_rows = []
    source_log = []

    excel_files = get_excel_files()

    for file in excel_files:
        sheet, df = find_sheet_with_columns(file, MASTER_REQUIRED_COLUMNS)

        if df is None:
            continue

        df = df[MASTER_REQUIRED_COLUMNS].copy()
        df = clean_dataframe_as_text(df)

        df = df[
            (df["Вътрешен номер"].astype(str).str.strip() != "") |
            (df["Активен номер"].astype(str).str.strip() != "")
        ]

        df["source_file"] = file
        df["source_sheet"] = sheet

        all_master_rows.append(df)
        source_log.append(f"{file} / {sheet}")

    if not all_master_rows:
        empty = pd.DataFrame(
            columns=MASTER_REQUIRED_COLUMNS + ["source_file", "source_sheet"]
        )
        return empty, source_log

    master = pd.concat(all_master_rows, ignore_index=True)
    master = clean_dataframe_as_text(master)

    master["_key_internal"] = master["Вътрешен номер"].map(normalize_key)
    master["_key_active"] = master["Активен номер"].map(normalize_key)
    master["_dedupe_key"] = (
        master["_key_internal"] + "||" + master["_key_active"]
    )

    master = master.drop_duplicates(
        subset=["_dedupe_key"],
        keep="first"
    )

    master = master.drop(
        columns=["_key_internal", "_key_active", "_dedupe_key"]
    )

    master = master.reset_index(drop=True)

    return master, source_log


def save_master_database(df):
    df = df.copy()

    for col in MASTER_REQUIRED_COLUMNS:
        if col not in df.columns:
            df[col] = ""

    ordered_cols = (
        MASTER_REQUIRED_COLUMNS
        + [c for c in df.columns if c not in MASTER_REQUIRED_COLUMNS]
    )

    df = df[ordered_cols]
    df = clean_dataframe_as_text(df)
    df.to_csv(MASTER_DB_FILE, index=False, encoding="utf-8-sig")


def load_master_database():
    if os.path.exists(MASTER_DB_FILE):
        df = pd.read_csv(
            MASTER_DB_FILE,
            dtype=str,
            keep_default_na=False
        )

        df = clean_dataframe_as_text(df)

        for col in MASTER_REQUIRED_COLUMNS:
            if col not in df.columns:
                df[col] = ""

        return df

    master, _ = build_master_database_from_excels()
    save_master_database(master)
    return master


# ======================================================
# POSTGRESQL SAVE / LOAD / DELETE
# ======================================================

def save_differences_database(df):

    if df is None:
        st.error(
            "Записът е блокиран: няма подадена таблица."
        )
        st.stop()

    df = df.copy()

    df = df.loc[
        :,
        ~df.columns.duplicated()
    ].copy()

    # ==========================================
    # ДОБАВЯНЕ НА ЛИПСВАЩИТЕ КОЛОНИ
    # ==========================================

    for col in DIFFERENCES_COLUMNS:

        if col not in df.columns:
            df[col] = ""

    # ==========================================
    # ПРЕМАХВАНЕ НА НАПЪЛНО ПРАЗНИТЕ РЕДОВЕ
    # ==========================================

    key_columns = [
        "Вътрешен номер",
        "Активен номер",
        "Vendor No",
        "Номер прием",
        "Invoice No"
    ]

    df = df[
        df[key_columns]
        .fillna("")
        .astype(str)
        .apply(
            lambda column:
            column.str.strip()
        )
        .ne("")
        .any(axis=1)
    ].copy()
    
    # ==========================================
    # ЗАЩИТА СРЕЩУ ЗАНУЛЯВАНЕ
    # ==========================================

    try:

        with get_engine().connect() as conn:

            current_rows = conn.execute(
                text(
                    "SELECT COUNT(*) FROM differences"
                )
            ).scalar()

    except Exception:

        current_rows = 0

    new_rows = len(df)

    is_filtered = st.session_state.get(
        "filtered_mode",
        False
    )

    if (
        not is_filtered
        and current_rows >= MIN_SAFE_ROWS
        and new_rows < current_rows * 0.5
    ):

        st.error(
            f"🚨 БЛОКИРАН ЗАПИС!\n"
            f"Редове в PostgreSQL: {current_rows}\n"
            f"Редове за запис: {new_rows}"
        )

        st.stop()

    # Празна таблица не трябва автоматично
    # да изтрива или заменя PostgreSQL базата.

    if df.empty:

        if current_rows > 0:

            st.error(
                "🚨 БЛОКИРАН ЗАПИС! "
                "Получена е празна таблица, "
                "но PostgreSQL съдържа данни."
            )

            st.stop()

        return {
            "inserted": 0,
            "updated": 0
        }

    # ==========================================
    # ПОДГОТОВКА НА SQL
    # ==========================================

    quoted_columns = [
        quote_postgres_identifier(col)
        for col in DIFFERENCES_COLUMNS
    ]

    insert_columns_sql = ", ".join(
        quoted_columns
    )

    insert_values_sql = ", ".join(
        [
            f":value_{index}"
            for index in range(
                len(DIFFERENCES_COLUMNS)
            )
        ]
    )

    update_set_sql = ", ".join(
        [
            (
                f"{quote_postgres_identifier(col)} "
                f"= :value_{index}"
            )
            for index, col
            in enumerate(DIFFERENCES_COLUMNS)
        ]
    )

    insert_sql = text(
        f"""
        INSERT INTO differences (
            {insert_columns_sql}
        )
        VALUES (
            {insert_values_sql}
        )
        """
    )

    update_sql = text(
        f"""
        UPDATE differences
        SET {update_set_sql}
        WHERE id = :row_id
        """
    )


    inserted_count = 0
    updated_count = 0

    # ==========================================
    # ЕДНА ТРАНЗАКЦИЯ ЗА ЦЕЛИЯ SAVE
    # ==========================================

    skipped_count = 0

    try:

        with get_engine().begin() as conn:

            selected_columns_sql = ", ".join(
                ["id"] +
                [
                    quote_postgres_identifier(col)
                    for col in DIFFERENCES_COLUMNS
                ]
            )

            existing_rows_result = conn.execute(
                text(
                    f"""
                    SELECT {selected_columns_sql}
                    FROM differences
                    """
                )
            ).mappings().all()

            existing_rows_by_id = {}

            for existing_row in existing_rows_result:

                existing_id = existing_row.get("id")

                if existing_id is None:
                    continue

                existing_rows_by_id[
                    int(existing_id)
                ] = existing_row

            for _, row in df.iterrows():

                parameters = {}
                current_values = {}

                for index, col in enumerate(
                    DIFFERENCES_COLUMNS
                ):

                    clean_value = clean_text(
                        row.get(
                            col,
                            ""
                        )
                    )

                    parameters[
                        f"value_{index}"
                    ] = clean_value

                    current_values[col] = clean_value

                row_id_text = clean_text(
                    row.get(
                        "id",
                        ""
                    )
                )

                row_id = None

                if row_id_text not in [
                    "",
                    "None",
                    "nan"
                ]:

                    try:

                        row_id = int(
                            float(row_id_text)
                        )

                    except Exception:

                        row_id = None

                if (
                    row_id is not None
                    and row_id in existing_rows_by_id
                ):

                    existing_row = (
                        existing_rows_by_id[row_id]
                    )

                    row_changed = False

                    for col in DIFFERENCES_COLUMNS:

                        old_value = clean_text(
                            existing_row.get(
                                col,
                                ""
                            )
                        )

                        new_value = current_values[col]

                        if old_value != new_value:

                            row_changed = True
                            break

                    if not row_changed:

                        skipped_count += 1
                        continue

                    update_parameters = (
                        parameters.copy()
                    )

                    update_parameters[
                        "row_id"
                    ] = row_id

                    result = conn.execute(
                        update_sql,
                        update_parameters
                    )

                    updated_count += (
                        result.rowcount
                    )

                    continue

                conn.execute(
                    insert_sql,
                    parameters
                )

                inserted_count += 1

    except Exception as e:

        st.error(
            "Критична грешка при запис "
            f"в PostgreSQL: "
            f"{type(e).__name__}: {e}"
        )

        st.stop()
    load_differences_database.clear()
    return {
        "inserted": inserted_count,
        "updated": updated_count,
        "skipped": skipped_count
    }


def save_editor_changes_by_id(original, edited):
    """Save only actual changed cells; filtered rows cannot overwrite hidden rows."""
    old = original.copy()
    old["id"] = old["id"].map(clean_text)
    old = old.set_index("id", drop=False)
    new = edited.copy()
    updated = 0
    inserted = 0
    with get_engine().begin() as conn:
        for _, row in new.iterrows():
            row_id = clean_text(row.get("id", ""))
            if row_id and row_id in old.index:
                before = old.loc[row_id]
                changed = {col: clean_text(row.get(col, "")) for col in DIFFERENCES_COLUMNS
                           if clean_text(row.get(col, "")) != clean_text(before.get(col, ""))}
                if changed:
                    setters = ", ".join(f"{quote_postgres_identifier(col)} = :v{i}" for i, col in enumerate(changed))
                    params = {f"v{i}": value for i, value in enumerate(changed.values())}
                    params["row_id"] = int(row_id)
                    updated += conn.execute(text(f"UPDATE differences SET {setters} WHERE id = :row_id"), params).rowcount
            elif not row_id:
                values = {col: clean_text(row.get(col, "")) for col in DIFFERENCES_COLUMNS}
                if not any(values.get(col) for col in ("Вътрешен номер", "Активен номер", "Vendor No", "Номер прием", "Invoice No")):
                    continue
                names = ", ".join(quote_postgres_identifier(col) for col in values)
                binds = ", ".join(f":v{i}" for i in range(len(values)))
                params = {f"v{i}": value for i, value in enumerate(values.values())}
                inserted += conn.execute(text(f"INSERT INTO differences ({names}) VALUES ({binds})"), params).rowcount
    load_differences_database.clear()
    return updated, inserted

def load_differences_database_csv():

    # Оставена е само за съвместимост
    # със старите извиквания в приложението.
    # Основният източник вече е PostgreSQL.

    return load_differences_database()

@st.cache_data(ttl=30)
def load_differences_database():

    try:

        selected_columns = ", ".join(
            [
                "id"
            ]
            +
            [
                quote_postgres_identifier(col)
                for col in DIFFERENCES_COLUMNS
            ]
        )

        query = text(
            f"""
            SELECT
                {selected_columns}
            FROM differences
            ORDER BY id
            """
        )

        with get_engine().connect() as conn:

            postgres_df = pd.read_sql(
                query,
                conn
            )

        postgres_df = (
            prepare_differences_dataframe(
                postgres_df,
                keep_id=True
            )
        )

        if "Vendor No" in postgres_df.columns:
            postgres_df = postgres_df.sort_values(
                by=["Доставчик", "Vendor No", "Номер прием"],
                kind="stable",
                na_position="last"
            )
        if "Price" in postgres_df.columns:
            postgres_df["Price"] = (
                postgres_df["Price"]
                .astype(str)
                .str.strip()
                .str.replace(".", ",", regex=False)
            )
        return postgres_df.reset_index(
            drop=True
        )

    except Exception as e:

        # КРИТИЧНО:
        # При проблем с PostgreSQL НЕ връщаме
        # празна таблица, защото това би изглеждало
        # като валидна празна база.

        st.error(
            "Критична грешка при зареждане "
            f"от PostgreSQL: {type(e).__name__}: {e}"
        )

        st.error(
            "Данните не са занулени. "
            "Приложението спира зареждането, "
            "за да не запише празна таблица."
        )

        st.stop()


def delete_differences_by_ids(
    ids_to_delete
):

    clean_ids = []

    for value in ids_to_delete:

        value = clean_text(value)

        if value in [
            "",
            "None",
            "nan"
        ]:
            continue

        try:

            clean_ids.append(
                int(
                    float(value)
                )
            )

        except Exception:

            continue

    clean_ids = sorted(
        set(clean_ids)
    )

    if not clean_ids:
        return 0

    deleted_count = 0

    delete_sql = text(
        """
        DELETE FROM differences
        WHERE id = :row_id
        """
    )

    try:

        # Всички удаления са в една транзакция.
        # При грешка транзакцията се връща назад.

        with get_engine().begin() as conn:

            for row_id in clean_ids:

                result = conn.execute(
                    delete_sql,
                    {
                        "row_id": row_id
                    }
                )

                deleted_count += (
                    result.rowcount
                )

    except Exception as e:

        st.error(
            "Критична грешка при изтриване "
            f"от PostgreSQL: {type(e).__name__}: {e}"
        )

        st.stop()
    load_differences_database.clear()
    
    return deleted_count

# ======================================================
# SQLITE ID MIGRATION
# ======================================================

def migrate_sqlite_add_id():

    conn = get_connection()

    try:

        df = pd.read_sql(
            "SELECT * FROM differences",
            conn
        )

        df = df.loc[:, ~df.columns.duplicated()].copy()

        if "id" in df.columns:
            conn.close()
            return "SQLite таблицата вече има ID колона."

        for col in DIFFERENCES_COLUMNS:
            if col not in df.columns:
                df[col] = ""

        df = df[DIFFERENCES_COLUMNS]

        df = clean_dataframe_as_text(df)

        conn.execute("DROP TABLE IF EXISTS differences")

        columns_sql = ", ".join(
            [f'"{col}" TEXT' for col in DIFFERENCES_COLUMNS]
        )

        conn.execute(
            f"""
            CREATE TABLE differences (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                {columns_sql}
            )
            """
        )

        df.to_sql(
            "differences",
            conn,
            if_exists="append",
            index=False
        )

        conn.commit()

        conn.close()

        return f"Добавена е ID колона. Мигрирани редове: {len(df)}"

    except Exception as e:

        conn.close()

        return f"Грешка при ID миграция: {e}"


def dataframe_hash(df):

    if df is None or df.empty:
        return "empty"

    raw = df.to_csv(
        index=False
    ).encode(
        "utf-8",
        errors="ignore"
    )

    return hashlib.md5(raw).hexdigest()


def safe_numeric(series):

    return pd.to_numeric(
        series.astype(str).str.replace(
            ",",
            ".",
            regex=False
        ),
        errors="coerce"
    ).fillna(0)

def make_master_lookup(master_df):
    lookup_internal = {}
    lookup_active = {}

    if master_df.empty:
        return lookup_internal, lookup_active

    for _, row in master_df.iterrows():
        internal = normalize_key(row.get("Вътрешен номер", ""))
        active = normalize_key(row.get("Активен номер", ""))

        record = {
            "Доставчик": clean_text(row.get("Доставчик", "")),
            "Vendor No": clean_text(row.get("Vendor No", "")),
            "Вътрешен номер": clean_text(row.get("Вътрешен номер", "")),
            "Активен номер": clean_text(row.get("Активен номер", "")),
            "Ref. Number SUPPLIER": clean_text(
                row.get("Ref. Number SUPPLIER", "")
            ),
            "Price": clean_text(row.get("Price", "")),
        }

        if internal and internal not in lookup_internal:
            lookup_internal[internal] = record

        if active and active not in lookup_active:
            lookup_active[active] = record

    return lookup_internal, lookup_active


def autofill_claims_from_master(claims_df, master_df):
    claims_df = claims_df.copy()

    for col in DIFFERENCES_COLUMNS:
        if col not in claims_df.columns:
            claims_df[col] = ""

    claims_df = claims_df[DIFFERENCES_COLUMNS]
    claims_df = clean_dataframe_as_text(claims_df)

    lookup_internal, lookup_active = make_master_lookup(master_df)

    filled_rows = []

    for _, row in claims_df.iterrows():
        row = row.copy()

        internal_key = normalize_key(row.get("Вътрешен номер", ""))
        active_key = normalize_key(row.get("Активен номер", ""))

        match = None

        if internal_key in lookup_internal:
            match = lookup_internal[internal_key]
        elif active_key in lookup_active:
            match = lookup_active[active_key]

        if match:
            for field in [
                "Доставчик",
                "Vendor No",
                "Вътрешен номер",
                "Активен номер",
                "Ref. Number SUPPLIER",
                "Price",
            ]:
                if clean_text(row.get(field, "")) == "":
                    row[field] = match.get(field, "")

            row["Ref. Number SUPPLIER"] = match.get(
                "Ref. Number SUPPLIER",
                ""
            )

            row["Price"] = match.get("Price", "")

        if clean_text(row.get("Склад за дост.", "")) == "":
            row["Склад за дост."] = "B01"

        if clean_text(row.get("Дата на подаване", "")) == "":
            row["Дата на подаване"] = datetime.now().strftime("%d.%m.%Y")

        if clean_text(row.get("СТАТУС - Попълва се от централата!", "")) == "":
            row["СТАТУС - Попълва се от централата!"] = "Нова"

        filled_rows.append(row)

    result = pd.DataFrame(filled_rows)
    result = result[DIFFERENCES_COLUMNS]
    return result


# Special submission methods extracted from the "вендори" worksheet, column F.
# Zero/empty means standard submission and is intentionally left blank.
SPECIAL_SUBMISSION_BY_VENDOR = {'VEN0000263': 'дел+позицията в деливърито',
 'VEN0000287': '4 дни срок!',
 'VEN0000375': 'бланка',
 'VEN0000779': 'деливъри задължително',
 'VEN0000941': 'Проверка в списъка на Сашо в табче ЕЛРИНГ!',
 'VEN0001078': '4 дни срок!',
 'VEN0001138': 'бланка',
 'VEN0001241': 'бланка',
 'VEN0001243': 'бланка',
 'VEN0001254': 'бланка',
 'VEN0001259': 'teccom-portal.tecalliance.net/returns/claimlist',
 'VEN0001260': 'https://teccom-portal.tecalliance.net/returns/claimlist',
 'VEN0001277': 'https://partnerportal.dieseltechnic.com/en/infocenter/forms',
 'VEN0001317': 'https://afjt3vcvh.accounts.ondemand.com/saml2/idp/sso/afjt3vcvh.accounts.ondemand.com',
 'VEN0001327': 'да се подава номерът, който започва с 3',
 'VEN0001367': 'нова процедура',
 'VEN0001590': 'mail + искат salec doc,line, package number',
 'VEN0001711': 'teccom-portal.tecalliance.net/returns/claimlist',
 'VEN0001842': 'https://afjt3vcvh.accounts.ondemand.com/saml2/idp/sso/afjt3vcvh.accounts.ondemand.com',
 'VEN0002107': 'бланка',
 'VEN0002547': 'teccom-portal.tecalliance.net/returns/claimlist',
 'VEN0002668': 'https://afjt3vcvh.accounts.ondemand.com/saml2/idp/sso/afjt3vcvh.accounts.ondemand.com',
 'VEN0003043': 'https://afjt3vcvh.accounts.ondemand.com/saml2/idp/sso/afjt3vcvh.accounts.ondemand.com',
 'VEN0003409': 'бланка',
 'VEN0003781': 'НЕ КЕЙС!',
 'VEN0003948': 'package/sales doc+line',
 'VEN0003964': 'деливъри №'}
SPECIAL_SUBMISSION_BY_NAME = {'ALKAR AUTOMOTIVE S.A.U.': 'деливъри №',
 'ASSO MARMITTE SRL': 'да се подава номерът, който започва с 3',
 'CONTITECH ANTRIEBSSYSTEME GMBH': 'дел+позицията в деливърито',
 'DE-GA OTOMOTİV SAN VE TİC A.Ş': 'бланка',
 'DIESEL TECHNIC SE': 'https://partnerportal.dieseltechnic.com/en/infocenter/forms',
 'DUBHE S.R.L.': 'бланка',
 'ELRINGKLINGER AG': 'Проверка в списъка на Сашо в табче ЕЛРИНГ!',
 'EUROBUMP OTOMOTIV SANAYI VE TICARET ANONIM SIRKETI': 'балнка',
 'FEDERAL MOGUL GLOBAL AFTERMARKET EMEA BVBA HUNGARI': 'https://afjt3vcvh.accounts.ondemand.com/saml2/idp/sso/afjt3vcvh.accounts.ondemand.com',
 'FEDERAL-MOGUL GLOBAL AFTERMARKET EMEA BV': 'https://afjt3vcvh.accounts.ondemand.com/saml2/idp/sso/afjt3vcvh.accounts.ondemand.com',
 'FEDERAL-MOGUL GLOBAL AFTERMARKET EMEA BV.': 'https://afjt3vcvh.accounts.ondemand.com/saml2/idp/sso/afjt3vcvh.accounts.ondemand.com',
 'FEDERAL-MOGUL GLOBAL AFTERMARKET EMEA BV.PL': 'https://afjt3vcvh.accounts.ondemand.com/saml2/idp/sso/afjt3vcvh.accounts.ondemand.com',
 'FRECCIA INTERNATIONAL S.R.L.': 'бланка',
 'HERTH+BUSS MOBILITY SOLUTIONS GMBH & CO. KG': 'https://teccom-portal.tecalliance.net/returns/claimlist',
 'INTER CARS SA HSN TUNNEL': 'нова процедура',
 'KYB EUROPE GMBH': 'бланка',
 'MAGNETI MARELLI AFTERMARKET': 'бланка',
 'MAHLE AFTERMARKET GMBH': 'teccom-portal.tecalliance.net/returns/claimlist',
 'MAHLE AFTERMARKET ITALY S.P.A': 'teccom-portal.tecalliance.net/returns/claimlist',
 'MAHLE AFTERMARKET POLAND': 'teccom-portal.tecalliance.net/returns/claimlist',
 'OSRAM D.O.O': '4 дни срок!',
 'PHINIA DELPHI UK LTD': 'бланка',
 'ROBERT BOSCH S.R.L.': 'деливъри задължително',
 'SKF EUROTRADE AB': 'mail + искат salec doc,line, package number',
 'SKF VERTEVO BELGIUM NV': 'package/sales doc+line',
 'TYC EUROPE B.V.': 'бланка',
 'TYC EUROPE B.V. IMPORT CHINA': 'бланка',
 'ZF FRIEDRICHSHAFEN AG_CZ': 'НЕ КЕЙС!',
 'ОСРАМ ЕООД': '4 дни срок!'}
AMBIGUOUS_SUBMISSION_VENDOR_IDS = ['VEN0003080']

def submission_method_for_new_claim(vendor_no, vendor_name):
    vendor = str(vendor_no or "").strip().upper()
    name = str(vendor_name or "").strip().upper()
    if vendor in AMBIGUOUS_SUBMISSION_VENDOR_IDS:
        return SPECIAL_SUBMISSION_BY_NAME.get(name, "")
    return SPECIAL_SUBMISSION_BY_VENDOR.get(vendor, "")

def read_new_claims_upload(uploaded_file):
    """
    Чете директно два листа от upload файла:

    1) Sheet1
       - съдържа основните данни от Нави
       - Quantity = QTY по Нави

    2) Разлики
       - съдържа реалната разлика
       - Quantity = Difference

    Логика:
    QTY = Sheet1 Quantity
    Difference = Разлики Quantity
    Received QTY = QTY + Difference

    Ref. Number SUPPLIER:
    Първо търси по Item No в cros.ref файловете.
    Ако не намери - оставя Supplier Ref Num от Sheet1.

    Начин на подаване:
    Взима се от Sharepoint_Разлики_2026.xlsx по доставчик.
    Ако няма намерена информация - остава празно.
    """

    try:
        sheet1 = pd.read_excel(
            uploaded_file,
            sheet_name="Sheet1",
            dtype=object,
            engine="openpyxl"
        )

        diff_sheet = pd.read_excel(
            uploaded_file,
            sheet_name="Разлики",
            dtype=object,
            engine="openpyxl"
        )

    except Exception as e:
        st.error(f"Грешка при четене на файла: {e}")
        return pd.DataFrame(columns=DIFFERENCES_COLUMNS)

    if sheet1.empty:
        st.error("Sheet1 е празен.")
        return pd.DataFrame(columns=DIFFERENCES_COLUMNS)

    if diff_sheet.empty:
        st.error("Sheet 'Разлики' е празен.")
        return pd.DataFrame(columns=DIFFERENCES_COLUMNS)

    sheet1 = normalize_columns(sheet1)
    sheet1 = clean_dataframe_as_text(sheet1)

    diff_sheet = normalize_columns(diff_sheet)
    diff_sheet = clean_dataframe_as_text(diff_sheet)

    # ==================================================
    # CROSS REFERENCE LOOKUP
    # ==================================================
    cross_ref_lookup = load_cross_reference_lookup()

    price_lookup = load_price_lookup()

    # Submission instructions are assigned only to newly imported claims.
    # The lookup is embedded in this app and does not read SharePoint at runtime.

    required_sheet1_columns = [
        "Location Code",
        "Vendor Name",
        "Buy-from Vendor No_",
        "Receipt No",
        "Item No",
        "Active No",
        "Delivery No",
        "Invoice No",
        "InvoiceDate",
        "Supplier Ref Num",
        "Price per Invoice",
        "Quantity",
        "Receipt Date",
        "Brand",
        "PM Responsible",
    ]

    required_diff_columns = [
        "Вътрешен №",
        "Активен №",
        "Quantity",
    ]

    missing_sheet1 = [
        col for col in required_sheet1_columns
        if col not in sheet1.columns
    ]

    missing_diff = [
        col for col in required_diff_columns
        if col not in diff_sheet.columns
    ]

    if missing_sheet1:
        st.error(
            "В Sheet1 липсват колони: "
            + ", ".join(missing_sheet1)
        )
        return pd.DataFrame(columns=DIFFERENCES_COLUMNS)

    if missing_diff:
        st.error(
            "В sheet 'Разлики' липсват колони: "
            + ", ".join(missing_diff)
        )
        return pd.DataFrame(columns=DIFFERENCES_COLUMNS)

    # ==================================================
    # LOOKUP ЗА DIFFERENCE ОТ SHEET "Разлики"
    # Ключът задължително включва Номер прием, за да не се
    # взема стара разлика за същия артикул от друг прием.
    # ==================================================
    from collections import defaultdict, deque

    diff_lookup_receipt_full = defaultdict(deque)
    diff_lookup_receipt_internal = defaultdict(deque)

    for _, diff_row in diff_sheet.iterrows():
        receipt = normalize_key(diff_row.get("Номер прием", ""))
        internal = normalize_key(diff_row.get("Вътрешен №", ""))
        active = normalize_key(diff_row.get("Активен №", ""))
        qty = clean_text(diff_row.get("Quantity", ""))
        if receipt and (internal or active):
            diff_lookup_receipt_full[(receipt, internal, active)].append(qty)
        if receipt and internal:
            diff_lookup_receipt_internal[(receipt, internal)].append(qty)

    def get_difference_for_row(row):
        receipt = normalize_key(row.get("Receipt No", ""))
        internal = normalize_key(row.get("Item No", ""))
        active = normalize_key(row.get("Active No", ""))
        full_key = (receipt, internal, active)
        fallback_key = (receipt, internal)
        if diff_lookup_receipt_full[full_key]:
            value = diff_lookup_receipt_full[full_key].popleft()
            if diff_lookup_receipt_internal[fallback_key]:
                diff_lookup_receipt_internal[fallback_key].popleft()
            return value
        if diff_lookup_receipt_internal[fallback_key]:
            return diff_lookup_receipt_internal[fallback_key].popleft()
        return "0"

    # Delivery number comes from column B of the Разлики sheet.
    # The other identically named column (H) is not the requested number.
    delivery_col = "Доставка №"
    delivery_by_full = {}
    delivery_by_internal = {}
    for _, source_row in diff_sheet.iterrows():
        receipt_key = normalize_key(source_row.get("Номер прием", ""))
        item_key = normalize_key(source_row.get("Вътрешен №", ""))
        active_key = normalize_key(source_row.get("Активен №", ""))
        delivery_number = clean_text(source_row.get(delivery_col, ""))
        if not delivery_number:
            continue
        delivery_by_full.setdefault((receipt_key, item_key, active_key), delivery_number)
        if item_key:
            delivery_by_internal.setdefault((receipt_key, item_key), delivery_number)
    def delivery_number_for_row(receipt, item, active):
        receipt_key = normalize_key(receipt)
        item_key = normalize_key(item)
        active_key = normalize_key(active)
        return delivery_by_full.get((receipt_key, item_key, active_key),
                                    delivery_by_internal.get((receipt_key, item_key), ""))
    # ==================================================
    # ОСНОВНА ТАБЛИЦА
    # ==================================================

    result = pd.DataFrame(columns=DIFFERENCES_COLUMNS)

    result["Склад за дост."] = sheet1["Location Code"]

    result["Доставчик"] = sheet1["Vendor Name"]

    result["Vendor No"] = sheet1["Buy-from Vendor No_"]

    result["Начин на подаване"] = [
        submission_method_for_new_claim(vendor, name)
        for vendor, name in zip(result["Vendor No"], result["Доставчик"])
    ]

    result["Номер прием"] = sheet1["Receipt No"]

    result["Вътрешен номер"] = sheet1["Item No"]
    
    result["Вътрешен номер"].head(5).tolist()

    result["Активен номер"] = sheet1["Active No"]

    result["Delivery No"] = sheet1["Delivery No"]

    result["Invoice No"] = sheet1["Invoice No"]

    result["Invoice Date"] = sheet1["InvoiceDate"]

    # ==================================================
    # Ref. Number SUPPLIER
    # ==================================================

    fallback_supplier_ref = sheet1["Supplier Ref Num"].map(clean_text)

    result["Ref. Number SUPPLIER"] = sheet1["Item No"].apply(
        lambda x: cross_ref_lookup.get(
            normalize_key(x),
            ""
        )
    )

    result["Ref. Number SUPPLIER"] = result[
        "Ref. Number SUPPLIER"
    ].where(
        result["Ref. Number SUPPLIER"].astype(str).str.strip() != "",
        fallback_supplier_ref
    )

    result["Price"] = sheet1["Price per Invoice"]

    # ==================================================
    # PRICE FIX FOR QTY = 0 FROM SHEET1
    # ==================================================

    qty_numeric = pd.to_numeric(
        sheet1["Quantity"].astype(str).str.replace(",", ".", regex=False),
        errors="coerce"
    ).fillna(0)

    # Векторно попълване само за нулеви количества.
    # Запазва оригиналната цена при липсващ запис в справочника.
    zero_qty = qty_numeric.eq(0)
    if zero_qty.any() and price_lookup:
        internal_keys = result.loc[zero_qty, "Вътрешен номер"].map(normalize_key)
        replacement_prices = internal_keys.map(price_lookup)
        valid_prices = replacement_prices.notna()
        result.loc[replacement_prices.index[valid_prices], "Price"] = replacement_prices.loc[valid_prices]

    # QTY идва от Sheet1 Quantity
    result["QTY"] = sheet1["Quantity"]

    # Последни колони от Sheet1
    result["Receipt Date"] = sheet1["Receipt Date"].map(receipt_date_only)

    result["Brand"] = sheet1.get("Brand", "")

    result["PM Responsible"] = sheet1.get("PM Responsible", "")

    # Difference идва от лист Разлики -> Quantity
    result["Difference"] = sheet1.apply(
     get_difference_for_row,
     axis=1
    )
    result["Доставка №"] = sheet1.apply(
        lambda row: delivery_number_for_row(row.get("Receipt No", ""),
                                            row.get("Item No", ""),
                                            row.get("Active No", "")), axis=1
    )

    # ==================================================
    # ДОБАВЯНЕ НА РЕДОВЕ ОТ "Разлики", КОИТО ЛИПСВАТ В Sheet1
    # Пример: плюс артикули, които са с QTY 0 по фактура.
    # QTY = 0
    # Difference = Quantity от лист Разлики
    # Received QTY = QTY + Difference
    # ==================================================

    def get_row_value(row, col_name, default=""):
        value = row.get(col_name, default)

        if isinstance(value, pd.Series):
            if len(value) == 0:
                return default
            return value.iloc[0]

        return value

    # Match the same receipt and item, not just an item found in another receipt.
    sheet1_keys_full = set()
    sheet1_keys_internal = set()
    supplier_names_by_vendor = {}
    for _, sheet1_row in sheet1.iterrows():
        receipt = normalize_key(sheet1_row.get("Receipt No", ""))
        internal = normalize_key(sheet1_row.get("Item No", ""))
        active = normalize_key(sheet1_row.get("Active No", ""))
        vendor = normalize_key(sheet1_row.get("Buy-from Vendor No_", ""))
        supplier_name = clean_text(sheet1_row.get("Vendor Name", ""))
        if vendor and supplier_name and vendor not in supplier_names_by_vendor:
            supplier_names_by_vendor[vendor] = supplier_name
        if receipt and (internal or active):
            sheet1_keys_full.add((receipt, internal, active))
        if receipt and internal:
            sheet1_keys_internal.add((receipt, internal))
    # Each uploaded file is a new set of discrepancies. Do not require its
    # receipt numbers to appear in Sheet1.
    extra_rows = []

    for _, diff_row in diff_sheet.iterrows():
        diff_receipt_key = normalize_key(
            get_row_value(diff_row, "Номер прием", "")
        )
        diff_internal = normalize_key(
            get_row_value(diff_row, "Вътрешен №", "")
        )
        diff_active = normalize_key(
            get_row_value(diff_row, "Активен №", "")
        )
        if not (diff_internal or diff_active):
            continue
        if (diff_receipt_key, diff_internal, diff_active) in sheet1_keys_full:
            continue
        if diff_internal and (diff_receipt_key, diff_internal) in sheet1_keys_internal:
            continue
        diff_supplier = clean_text(
            get_row_value(diff_row, "Доставчик", "")
        )

        diff_vendor_no = clean_text(
            get_row_value(diff_row, "Доставчик №", "")
        )

        diff_receipt_no = clean_text(
            get_row_value(diff_row, "Номер прием", "")
        )
        # For zero-invoice rows, the exact vendor name in Sheet1 wins.
        # Never substitute a name from a different Vendor No.
        canonical_supplier = supplier_names_by_vendor.get(normalize_key(diff_vendor_no))
        if canonical_supplier:
            diff_supplier = canonical_supplier

        diff_quantity = clean_text(
            get_row_value(diff_row, "Quantity", "")
        )

        diff_delivery_no = clean_text(
            get_row_value(diff_row, "Доставка №", "")
        )

        extra_row = {}

        for col in DIFFERENCES_COLUMNS:
            extra_row[col] = ""

        extra_row["Склад за дост."] = "B01"

        extra_row["Доставчик"] = diff_supplier

        extra_row["Vendor No"] = diff_vendor_no

        extra_row["Начин на подаване"] = submission_method_for_new_claim(
            diff_vendor_no, diff_supplier
        )

        extra_row["Номер прием"] = diff_receipt_no

        extra_row["Вътрешен номер"] = clean_text(
            get_row_value(diff_row, "Вътрешен №", "")
        )

        extra_row["Активен номер"] = clean_text(
            get_row_value(diff_row, "Активен №", "")
        )

        extra_row["Delivery No"] = diff_delivery_no

        extra_row["Invoice No"] = ""

        extra_row["Invoice Date"] = ""

        extra_row["Ref. Number SUPPLIER"] = cross_ref_lookup.get(
            diff_internal,
            ""
        )

        extra_row["Price"] = price_lookup.get(
            diff_internal,
            ""
        )

        # Когато редът липсва в Sheet1, QTY по фактура е 0
        extra_row["QTY"] = "0"

        # Difference идва от лист Разлики
        extra_row["Difference"] = diff_quantity

        extra_row["Дата на подаване"] = datetime.now().strftime("%d.%m.%Y")

        extra_row["СТАТУС - Попълва се от централата!"] = "Нова"

        extra_row["№ документа за разлики"] = ""

        extra_row["Дата на обработка на докумнет"] = ""

        extra_row["Receipt Date"] = clean_text(
            get_row_value(diff_row, "Прием генериран на", "")
        )

        extra_row["Brand"] = ""

        extra_row["PM Responsible"] = ""

        extra_row["Допълнителен коментар"] = clean_text(
            get_row_value(diff_row, "Коментар", "")
        )
        extra_row["Доставка №"] = clean_text(get_row_value(diff_row, delivery_col, ""))

        extra_rows.append(extra_row)

    if extra_rows:
        extra_df = pd.DataFrame(extra_rows)
        result = pd.concat(
            [result, extra_df],
            ignore_index=True
        )

    # ==================================================
    # Diff Status
    # ==================================================

    result["Diff Status"] = result["Difference"].apply(
        lambda x: (
            "🔴 минус"
            if str(x).strip().startswith("-")
            else (
                "🟢 плюс"
                if str(x).strip() not in ["", "0"]
                else ""
            )
        )
    )

    # ==================================================
    # Received QTY = QTY + Difference
    # ==================================================

    qty_num = pd.to_numeric(
        result["QTY"].astype(str).str.replace(",", ".", regex=False),
        errors="coerce"
    ).fillna(0)

    diff_num = pd.to_numeric(
        result["Difference"].astype(str).str.replace(",", ".", regex=False),
        errors="coerce"
    ).fillna(0)

    result["Received QTY"] = (
        qty_num + diff_num
    )

    # ==================================================
    # Стойност тотал от Нави = Price × ABS(Difference)
    # Ако Price е празно при добавен ред от Разлики, стойността става 0.
    # ==================================================

    price_num = pd.to_numeric(
        result["Price"].astype(str).str.replace(",", ".", regex=False),
        errors="coerce"
    ).fillna(0)

    difference_abs = pd.to_numeric(
        result["Difference"].astype(str).str.replace(",", ".", regex=False),
        errors="coerce"
    ).fillna(0).abs()

    result["Стойност тотал от Нави"] = (
        price_num * difference_abs
    ).round(2)

    result["Дата на подаване"] = result["Дата на подаване"].apply(
        lambda x: datetime.now().strftime("%d.%m.%Y")
        if clean_text(x) == ""
        else x
    )

    result["СТАТУС - Попълва се от централата!"] = result[
        "СТАТУС - Попълва се от централата!"
    ].apply(
        lambda x: "Нова" if clean_text(x) == "" else x
    )

    for col in DIFFERENCES_COLUMNS:
        if col not in result.columns:
            result[col] = ""

    result = result[DIFFERENCES_COLUMNS]

    result = clean_dataframe_as_text(result)

    # ==================================================
    # КРИТИЧНО:
    # Принуждаваме тези колони да останат TEXT
    # ==================================================

    result["Ref. Number SUPPLIER"] = (
        result["Ref. Number SUPPLIER"]
        .astype(str)
        .str.strip()
    )

    result["Invoice No"] = (
        result["Invoice No"]
        .astype(str)
        .str.strip()
    )

    result["Delivery No"] = (
        result["Delivery No"]
        .astype(str)
        .str.strip()
    )

    result["Вътрешен номер"] = (
        result["Вътрешен номер"]
        .astype(str)
        .str.strip()
    )

    result["Активен номер"] = (
        result["Активен номер"]
        .astype(str)
        .str.strip()
    )

    result = result[
        (result["Вътрешен номер"].astype(str).str.strip() != "") |
        (result["Активен номер"].astype(str).str.strip() != "")
    ]

    # Финален формат за New Claims:
    # 1) групиране/подреждане по Vendor No
    # 2) цените се пазят като текст с десетична запетая
    if "Price" in result.columns:
        result["Price"] = (
            result["Price"]
            .astype(str)
            .str.strip()
            .str.replace(".", ",", regex=False)
        )

    if "Vendor No" in result.columns:
        result = result.sort_values(
            by=["Доставчик", "Vendor No", "Номер прием"],
            kind="stable",
            na_position="last"
        )

    return result.reset_index(drop=True)


def to_tsv(df):
    if df is None or df.empty:
        return ""

    return df.to_csv(index=False, sep="\t")

# ======================================================
# FAST NAVIGATION / EDITOR DISPLAY FORMATS
# ======================================================
EDITOR_MONEY_COLUMNS = ("Price", "Стойност тотал от Нави")
EDITOR_QTY_COLUMNS = ("QTY", "Received QTY", "Difference", "Намерени БРОЙКИ (след подаването им)")
EDITOR_DATE_COLUMNS = ("Invoice Date", "Дата на подаване", "Дата на обработка на докумнет", "Подадена информация към дост. за намерени бройки след подаването им (ДАТА)", "Receipt Date")

@st.cache_data(show_spinner=False, max_entries=3)
def cached_differences_excel(df):
    buffer = io.BytesIO()
    with pd.ExcelWriter(buffer, engine="openpyxl") as writer:
        with_display_spacers(df).to_excel(writer, index=False, sheet_name="Differences")
    return buffer.getvalue()

def format_editor_value(value, kind):
    original = clean_text(value)
    if not original:
        return original
    if kind == "date":
        parsed = pd.to_datetime(original, dayfirst=True, errors="coerce")
        return parsed.strftime("%d.%m.%Y") if pd.notna(parsed) else original
    try:
        number = float(original.replace(" ", "").replace("\u00a0", "").replace(",", "."))
        if not pd.notna(number) or not __import__("math").isfinite(number):
            return original
        if kind == "money":
            return f"{number:.2f}".replace(".", ",")
        return f"{number:g}".replace(".", ",")
    except (ValueError, OverflowError):
        return original

def format_editor_dataframe(df):
    formatted = df.copy()
    for col in EDITOR_MONEY_COLUMNS:
        if col in formatted:
            formatted[col] = formatted[col].map(lambda x: format_editor_value(x, "money"))
    for col in EDITOR_QTY_COLUMNS:
        if col in formatted:
            formatted[col] = formatted[col].map(lambda x: format_editor_value(x, "qty"))
    for col in EDITOR_DATE_COLUMNS:
        if col in formatted:
            formatted[col] = formatted[col].map(lambda x: format_editor_value(x, "date"))
    return formatted

def restore_editor_values(edited, original, displayed):
    """Keep exact stored TEXT for unchanged cells; do not alter IDs or row order."""
    restored = edited.copy()
    if not all("id" in df for df in (restored, original, displayed)):
        return restored
    # Reindex by row position only when row identity matches; new/deleted rows stay editable.
    count = min(len(restored), len(original), len(displayed))
    matching_ids = (restored["id"].iloc[:count].astype(str).reset_index(drop=True)
                    == original["id"].iloc[:count].astype(str).reset_index(drop=True))
    for col in (*EDITOR_MONEY_COLUMNS, *EDITOR_QTY_COLUMNS, *EDITOR_DATE_COLUMNS):
        if col not in restored or col not in original:
            continue
        same_value = (restored[col].iloc[:count].astype(str).reset_index(drop=True)
                      == displayed[col].iloc[:count].astype(str).reset_index(drop=True))
        positions = (matching_ids & same_value).to_numpy().nonzero()[0]
        if len(positions):
            restored.iloc[positions, restored.columns.get_loc(col)] = original.iloc[positions][col].to_numpy()
    return restored

# ======================================================
# STATE
# ======================================================

if "page" not in st.session_state:
    st.session_state.page = "Разлики"

if "differences_df" not in st.session_state:
    st.session_state.differences_df = load_differences_database()


if "preview_claims_df" not in st.session_state:
    st.session_state.preview_claims_df = pd.DataFrame(
        columns=DIFFERENCES_COLUMNS
    )

# UNDO / REDO

if "undo_stack" not in st.session_state:
    st.session_state.undo_stack = []

if "redo_stack" not in st.session_state:
    st.session_state.redo_stack = []
    
if "accounting_queue" not in st.session_state:
    st.session_state.accounting_queue = pd.DataFrame(
        columns=[
            "Вътрешен номер",
            "Активен номер",
            "Difference",
            "№ документа за разлики",
            "Дата на обработка на докумнет",
            "Допълнителен коментар",
            "Тип операция"
        ]
    )
if "supplier_queue" not in st.session_state:
    st.session_state.supplier_queue = pd.DataFrame(
        columns=[
            "Supplier",
            "Delivery",
            "Invoice No.",
            "Inv.date",
            "Ref. Number SUPPLIER",
            "QTY invoiced",
            "QTY delivered",
            "Difference",
            "Type of Difference",
            "remarks"
        ]
    )    

# ======================================================
# SQLITE INIT
# ======================================================

try:
    conn = get_connection()
    conn.close()
except Exception as e:
    st.error(f"SQLite error: {e}")

# ======================================================
# HEADER
# ======================================================

st.markdown('<div class="portal-header">', unsafe_allow_html=True)

h1 = st.container()

with h1:
    st.markdown(
        """
        <div class="title-box">
            DIFFERENCES PORTAL INTER CARS
        </div>
        """,
        unsafe_allow_html=True
    )

st.markdown('</div>', unsafe_allow_html=True)

# ======================================================
# TOP MENU
# ======================================================

st.markdown('<div class="menu-wrapper">', unsafe_allow_html=True)

m1, m2, m3, m4, m5, m6, m7 = st.columns(7)

with m1:
    if st.button("📋 Разлики"):
        st.session_state.page = "Разлики"

with m2:
    if st.button("➕ НОВИ РАЗЛИКИ"):
        if st.session_state.get("page") != "New Claims":
            st.session_state.preview_claims_df = pd.DataFrame(
                columns=DIFFERENCES_COLUMNS
            )
            st.session_state.pop("active_claims_upload_hash", None)
        st.session_state.page = "New Claims"

with m3:
    if st.button("💰 Към счетоводство"):
        st.session_state.page = "Счетоводство"

with m4:
    if st.button("📦 Към Доставчик"):
        st.session_state.page = "Към Доставчик"

with m7:
    if st.button("⚙️ Админ"):
        st.session_state.page = "Админ"

with m5:
    if st.button("📊 Статистика"):
        st.session_state.page = "📊 Статистика"
with m6:
    st.link_button("🔗 Към програма В01", "https://leads-academy-intercars.com/login", use_container_width=True)
st.markdown("</div>", unsafe_allow_html=True)

# Clear only the work queue of the page being left, not the shared Differences records.
previous_queue_page = st.session_state.get("previous_queue_page", st.session_state.page)
if previous_queue_page != st.session_state.page:
    if previous_queue_page == "Счетоводство":
        st.session_state.accounting_queue = st.session_state.accounting_queue.iloc[0:0].copy()
        st.session_state.pop("accounting_queue_editor", None)
    elif previous_queue_page == "Към Доставчик":
        st.session_state.supplier_queue = st.session_state.supplier_queue.iloc[0:0].copy()
        st.session_state.pop("supplier_queue_editor", None)
st.session_state.previous_queue_page = st.session_state.page

# ======================================================
# GLOBAL DATA
# ======================================================

differences_df = st.session_state.differences_df

# ======================================================
# PAGE: DIFFERENCES
# ======================================================

# Saved views are stored in PostgreSQL, not in the temporary Streamlit session.
DIF_DOC_COLUMNS = [
    "✅ Избор", "Доставчик", "Vendor No", "Вътрешен номер", "Активен номер",
    "Ref. Number SUPPLIER", "Difference", "Diff Status", "Стойност тотал от Нави",
    "Дата на подаване", "СТАТУС - Попълва се от централата!",
    "№ документа за разлики", "Дата на обработка на документ",
    "Намерени БРОЙКИ (след подаването им)",
    "Подадена информация към дост. за намерени бройки след подаването им (ДАТА)",
    "Receipt Date", "Brand", "PM Responsible", "Допълнителен коментар",
]
DIF_DOC_FILTERS = {
    "main_search": "", "filter_diff_status": "Всички", "filter_vendor_no": "Всички",
    "filter_supplier_name": "Всички", "filter_submission_date": "Всички",
    "filter_central_status": "Нова",
}

def ensure_saved_views_table():
    with get_engine().begin() as conn:
        conn.execute(text("CREATE TABLE IF NOT EXISTS differences_saved_views (name TEXT PRIMARY KEY, config TEXT NOT NULL)"))

def load_saved_view(name):
    import json
    ensure_saved_views_table()
    with get_engine().connect() as conn:
        data = conn.execute(text("SELECT config FROM differences_saved_views WHERE name = :name"), {"name": name}).scalar()
    return json.loads(data) if data else None

def save_named_view(name, config):
    import json
    ensure_saved_views_table()
    with get_engine().begin() as conn:
        conn.execute(text("INSERT INTO differences_saved_views (name, config) VALUES (:name, :config) ON CONFLICT (name) DO UPDATE SET config = EXCLUDED.config"), {"name": name, "config": json.dumps(config, ensure_ascii=False)})

@st.fragment
def render_differences_fast_selection():
    differences_df = st.session_state.differences_df.copy()
    # Apply saved filter values before Streamlit creates the selectbox widgets.
    pending = st.session_state.pop("dif_doc_apply_pending", None)
    if pending:
        for key, value in pending.items():
            st.session_state[key] = value

    # ==================================================
    # SEARCH
    # ==================================================
    search_area, search_spacer = st.columns([2, 3])
    with search_area:
        search = st.text_input(
            "Търсене в основния списък",
            placeholder="Доставчик, вътрешен номер, активен номер, номер прием...",
            key="main_search"
        )

    view_df = differences_df.copy()

    # ==================================================
    # CLEAR FILTER CALLBACK
    # ==================================================

    def clear_difference_filters():
        st.session_state["main_search"] = ""
        st.session_state["filter_diff_status"] = "Всички"
        st.session_state["filter_vendor_no"] = "Всички"
        st.session_state["filter_supplier_name"] = "Всички"
        st.session_state["filter_submission_date"] = "Всички"
        st.session_state["filter_central_status"] = "Всички"

    # ==================================================
    # FILTERS / SAVE BUTTONS
    # ==================================================

    # Compact left-aligned controls; spare space stays empty on wide screens.
    f1, f2, f3, f4, f5, filter_spacer = st.columns([1.25, 1.25, 1.25, 0.42, 0.65, 4.1])

    diff_status_values = (
        differences_df["Diff Status"]
        .fillna("")
        .astype(str)
        .str.strip()
    )

    diff_status_values = sorted(
        value
        for value in diff_status_values.unique().tolist()
        if value
    )

    with f1:
        diff_status_filter = st.selectbox(
            "➕➖ Diff Status",
            ["Всички"] + diff_status_values,
            key="filter_diff_status"
        )

    central_status_values = (
        differences_df["СТАТУС - Попълва се от централата!"]
        .fillna("")
        .astype(str)
        .str.strip()
    )

    central_status_values = sorted(
        value
        for value in central_status_values.unique().tolist()
        if value
    )

    with f3:
        central_status_filter = st.selectbox(
            "📌 Статус",
            ["Всички"] + central_status_values,
            key="filter_central_status"
        )

    vendor_source_df = differences_df.copy()

    if diff_status_filter != "Всички":
        vendor_source_df = vendor_source_df[
            vendor_source_df["Diff Status"]
            .fillna("")
            .astype(str)
            .str.strip()
            .eq(diff_status_filter)
        ]

    if central_status_filter != "Всички":
        vendor_source_df = vendor_source_df[
            vendor_source_df["СТАТУС - Попълва се от централата!"]
            .fillna("")
            .astype(str)
            .str.strip()
            .eq(central_status_filter)
        ]

    vendor_values = (
        vendor_source_df["Vendor No"]
        .fillna("")
        .astype(str)
        .str.strip()
    )

    vendor_values = sorted(
        [
            x
            for x in vendor_values.unique().tolist()
            if x != ""
        ]
    )

    current_vendor_filter = st.session_state.get(
        "filter_vendor_no",
        "Всички"
    )

    if current_vendor_filter not in (
        ["Всички"] + vendor_values
    ):
        st.session_state["filter_vendor_no"] = "Всички"

    with f2:
        vendor_filter = st.selectbox(
            "🏢 Vendor No",
            ["Всички"] + vendor_values,
            key="filter_vendor_no"
        )

    # Допълнителни филтри, приложими едновременно за плюсове и минуси.
    supplier_options = sorted(x for x in differences_df["Доставчик"].fillna("").astype(str).str.strip().unique() if x)
    date_options = sorted(
        (x for x in differences_df["Дата на подаване"].fillna("").astype(str).str.strip().unique() if x),
        key=lambda x: (pd.to_datetime(x, dayfirst=True, errors="coerce") is pd.NaT, pd.to_datetime(x, dayfirst=True, errors="coerce")),
        reverse=True,
    )
    for key, options in (("filter_supplier_name", supplier_options), ("filter_submission_date", date_options)):
        if st.session_state.get(key, "Всички") not in ["Всички"] + options:
            st.session_state[key] = "Всички"
    sf1, sf2, extra_filter_spacer = st.columns([1.25, 1.25, 6.65])
    with sf1:
        supplier_filter = st.selectbox("🏢 Доставчик", ["Всички"] + supplier_options, key="filter_supplier_name")
    with sf2:
        submission_date_filter = st.selectbox("📅 Дата на подаване", ["Всички"] + date_options, key="filter_submission_date")
    with f4:
        st.write("")
        st.write("")
        st.button(
            "❌",
            key="clear_filters_btn",
            on_click=clear_difference_filters,
            use_container_width=True
        )

    filters_active = (
        search.strip() != ""
        or diff_status_filter != "Всички"
        or vendor_filter != "Всички"
        or central_status_filter != "Всички"
        or supplier_filter != "Всички"
        or submission_date_filter != "Всички"
    )

    st.session_state["filtered_mode"] = filters_active

    # ==================================================
    # APPLY FILTERS
    # ==================================================

    if diff_status_filter != "Всички":
        view_df = view_df[
            view_df["Diff Status"]
            .fillna("")
            .astype(str)
            .str.strip()
            .eq(diff_status_filter)
        ]

    if vendor_filter != "Всички":
        view_df = view_df[
            view_df["Vendor No"]
            .fillna("")
            .astype(str)
            .str.strip()
            .eq(vendor_filter)
        ]

    if central_status_filter != "Всички":
        view_df = view_df[
            view_df["СТАТУС - Попълва се от централата!"]
            .fillna("")
            .astype(str)
            .str.strip()
            .eq(central_status_filter)
        ]

    if supplier_filter != "Всички":
        view_df = view_df[view_df["Доставчик"].fillna("").astype(str).str.strip().eq(supplier_filter)]
    if submission_date_filter != "Всички":
        view_df = view_df[view_df["Дата на подаване"].fillna("").astype(str).str.strip().eq(submission_date_filter)]
    if search.strip():
        search_value = search.strip().lower()

        mask = view_df.apply(
            lambda row: row.astype(str)
            .str.lower()
            .str.contains(search_value, na=False)
            .any(),
            axis=1
        )

        view_df = view_df[mask]

    # Compact view toggle; all configuration lives in Administration.
    view_space, view_button_col = st.columns([5, 2])
    with view_button_col:
        is_dif_doc = st.session_state.get("dif_doc_view_active", False)
        if st.button("↩️ Стандартна таблица" if is_dif_doc else "👁️ view dif doc",
                     key="toggle_dif_doc", use_container_width=True):
            if is_dif_doc:
                st.session_state["dif_doc_view_active"] = False
            else:
                try:
                    cfg = load_saved_view("view dif doc")
                    if cfg is None:
                        cfg = {"columns": DIF_DOC_COLUMNS, "filters": DIF_DOC_FILTERS}
                        save_named_view("view dif doc", cfg)
                    st.session_state["dif_doc_apply_pending"] = cfg.get("filters", {})
                    st.session_state["dif_doc_view_active"] = True
                except Exception as exc:
                    st.error(f"Неуспешно зареждане на изгледа: {exc}")
                    st.stop()
            st.rerun()
    active_view_columns = None
    if st.session_state.get("dif_doc_view_active"):
        active_config = load_saved_view("view dif doc") or {"columns": DIF_DOC_COLUMNS}
        active_view_columns = list(active_config.get("columns", DIF_DOC_COLUMNS))
        st.info("👁️ view dif doc: колоните са ограничени до запазения изглед. Отметките и масовата смяна на статус работят и тук.")

    # ==================================================
    # MAIN DATA EDITOR WITH ROW SELECT
    # ==================================================

    display_df = view_df.copy()
    display_df = display_df.loc[:, ~display_df.columns.duplicated()].copy()

    if "id" not in display_df.columns:
        display_df.insert(
            0,
            "id",
            ""
        )

    original_visible_ids = (
        display_df["id"]
        .astype(str)
        .map(clean_text)
        .tolist()
    )

    # Explicit select-all control applies to every row matching the current filters.
    selection_key = "differences_bulk_selected_ids"
    st.session_state.setdefault(selection_key, set())
    st.session_state.setdefault("differences_selection_revision", 0)
    filtered_ids = {x for x in original_visible_ids if x and x.isdigit()}
    all_selected = bool(filtered_ids) and filtered_ids.issubset(st.session_state[selection_key])
    select_all = st.checkbox(
        f"Избери всички по активния филтър ({len(filtered_ids)} реда)",
        value=all_selected,
        key="select_all_filtered_" + str(st.session_state["differences_selection_revision"]),
    )
    if select_all != all_selected:
        if select_all:
            st.session_state[selection_key] = set(st.session_state[selection_key]) | filtered_ids
        else:
            st.session_state[selection_key] = set(st.session_state[selection_key]) - filtered_ids
        st.session_state["differences_selection_revision"] += 1
        st.rerun()
    st.caption(f"Маркирани: {len(st.session_state[selection_key])} | По текущия филтър: {len(filtered_ids & st.session_state[selection_key])} от {len(filtered_ids)}")

    formatted_display_df = format_editor_dataframe(display_df)
    display_df_for_editor = with_display_spacers(formatted_display_df)

    if "✅ Избор" not in display_df_for_editor.columns:
        display_df_for_editor.insert(
            0,
            "✅ Избор",
            False
        )

    if "differences_bulk_selected_ids" in st.session_state:
        display_df_for_editor["✅ Избор"] = display_df_for_editor["id"].map(clean_text).isin(st.session_state["differences_bulk_selected_ids"])

    editor_column_order = None
    if active_view_columns is not None:
        # Include the checkbox explicitly; keep every original data column in
        # the underlying dataframe for safe ID-based edits and exports.
        editor_column_order = [c for c in active_view_columns if c in display_df_for_editor.columns]
        if "✅ Избор" not in editor_column_order:
            editor_column_order.insert(0, "✅ Избор")

    # Load per-column widths without altering existing editing types.
    view_widths = {col: 80 for col in display_df_for_editor.columns}
    try:
        saved = (load_saved_view("view dif doc") or {}).get("widths", {})
        view_widths.update({col: max(65, min(900, int(px))) for col, px in saved.items() if col in view_widths})
    except Exception:
        pass
    width_column_config = {
        col: st.column_config.Column(width=max(65, min(900, int(px))))
        for col, px in view_widths.items()
        if col in display_df_for_editor.columns and col not in (
            ["✅ Избор", "id", "СТАТУС - Попълва се от централата!"]
            + list(EDITOR_DATE_COLUMNS) + list(EDITOR_MONEY_COLUMNS) + list(EDITOR_QTY_COLUMNS)
        )
    }

    # Commit a changed status directly on editor change, without scanning/reloading
    # the entire database. The callback runs after the cell is committed.
    editor_key = "differences_editor_" + hashlib.md5(("|".join(original_visible_ids) + "|" + str(sorted(view_widths.items())) + "|" + str(st.session_state["differences_selection_revision"])).encode("utf-8")).hexdigest()[:12]
    status_field = "СТАТУС - Попълва се от централата!"
    def save_status_on_editor_change(widget_key, row_ids):
        edits = st.session_state.get(widget_key, {}).get("edited_rows", {})
        pending = []
        for row_index, changes in edits.items():
            if status_field not in changes:
                continue
            index = int(row_index)
            if 0 <= index < len(row_ids) and str(row_ids[index]).isdigit():
                pending.append((int(row_ids[index]), changes[status_field]))
        if not pending:
            return
        try:
            with get_engine().begin() as conn:
                sql = text(f"UPDATE differences SET {quote_postgres_identifier(status_field)} = :status WHERE id = :id")
                for row_id, status in pending:
                    conn.execute(sql, {"id": row_id, "status": status or ""})
            # Update the session copy so other pending editor changes remain intact.
            current = st.session_state.differences_df
            for row_id, status in pending:
                current.loc[current["id"].map(clean_text).eq(str(row_id)), status_field] = status or ""
            load_differences_database.clear()
            st.session_state["status_save_notice"] = f"Запазен статус за {len(pending)} реда."
        except Exception as exc:
            st.session_state["status_save_error"] = str(exc)

    if st.session_state.pop("status_save_error", None):
        st.error("Неуспешен запис на статус. Презареди таблицата и опитай отново.")
    if st.session_state.pop("status_save_notice", None):
        st.toast("Статусът е записан.")

    edited_df = st.data_editor(
        display_df_for_editor,
        column_order=editor_column_order,
        # Up to 13 visible rows; filtered results use only the space they need.
        height=38 + min(len(display_df_for_editor), 13) * 35 + 24,
        use_container_width=True,
        hide_index=True,
        num_rows="fixed",
        disabled=["id", "Празна L", "Празна S"],
        column_config={
            "✅ Избор": st.column_config.CheckboxColumn(
                "✅ Избор",
                required=False,
                width=view_widths.get("✅ Избор"),
            ),
            "id": st.column_config.TextColumn(
                "id",
                disabled=True,
                width=view_widths.get("id", 80),
            ),
            **{col: st.column_config.TextColumn(col, help="Дата: ДД.ММ.ГГГГ", width=view_widths.get(col)) for col in EDITOR_DATE_COLUMNS},
            **{col: st.column_config.TextColumn(col, help="Цена с два десетични знака", width=view_widths.get(col)) for col in EDITOR_MONEY_COLUMNS},
            **{col: st.column_config.TextColumn(col, help="Числова стойност", width=view_widths.get(col)) for col in EDITOR_QTY_COLUMNS},
            "СТАТУС - Попълва се от централата!": st.column_config.SelectboxColumn(
                "СТАТУС - Попълва се от централата!",
                options=STATUS_OPTIONS,
                required=False,
                width=view_widths.get("СТАТУС - Попълва се от централата!"),
            ),
            **width_column_config,
        },
        key=editor_key,
        on_change=save_status_on_editor_change,
        args=(editor_key, tuple(original_visible_ids)),
    )

    edited_df = edited_df.loc[:, ~edited_df.columns.duplicated()].copy()
    edited_df = restore_editor_values(edited_df, display_df, formatted_display_df)
    # A status already committed in the callback is not a pending autosave edit.
    saved_statuses = st.session_state.differences_df.set_index("id")[status_field]
    if status_field in edited_df.columns:
        for idx in edited_df.index:
            rid = clean_text(edited_df.at[idx, "id"])
            if rid in saved_statuses.index:
                current_status = clean_text(saved_statuses.loc[rid])
                if clean_text(edited_df.at[idx, status_field]) == current_status:
                    display_df.at[idx, status_field] = current_status

    if "id" not in edited_df.columns:
        edited_df.insert(
            0,
            "id",
            ""
        )

    # Persist checkbox selections by immutable ID across filters and reruns.
    selection_key = "differences_bulk_selected_ids"
    if selection_key not in st.session_state:
        st.session_state[selection_key] = set()
    visible_ids = set(original_visible_ids)
    checked_ids = set(edited_df.loc[edited_df["✅ Избор"].fillna(False).astype(bool), "id"].map(clean_text)) - {""}
    st.session_state[selection_key] = (st.session_state[selection_key] - visible_ids) | checked_ids
    bulk_ids = st.session_state[selection_key]
    st.caption(f"✅ Избрани редове: {len(bulk_ids)}. Отметките се пазят и при смяна на филтър.")
    bulk_col1, bulk_col2, bulk_col3 = st.columns([2, 1, 2])
    with bulk_col1:
        bulk_status = st.selectbox("Нов статус за избраните редове", [x for x in STATUS_OPTIONS if x], index=[x for x in STATUS_OPTIONS if x].index("Подадена"), key="bulk_status_target")
    with bulk_col2:
        st.write("")
        st.write("")
        apply_bulk = st.button("✅ Смени статуса", disabled=not bulk_ids, key="apply_bulk_status")
    with bulk_col3:
        st.write("")
        st.write("")
        clear_bulk = st.button("✖ Изчисти отметките", key="clear_bulk_selection")
    if clear_bulk:
        st.session_state[selection_key] = set()
        st.session_state["differences_selection_revision"] += 1
        st.rerun()
    if apply_bulk:
        ids_to_update = sorted(int(x) for x in bulk_ids if str(x).isdigit())
        if ids_to_update:
            try:
                status_col = quote_postgres_identifier("СТАТУС - Попълва се от централата!")
                with get_engine().begin() as conn:
                    count = 0
                    for row_id in ids_to_update:
                        count += conn.execute(text(f"UPDATE differences SET {status_col} = :status WHERE id = :row_id"),
                                              {"status": bulk_status, "row_id": row_id}).rowcount
                load_differences_database.clear()
                st.session_state.differences_df = load_differences_database()
                st.session_state[selection_key] = set()
                st.session_state["differences_selection_revision"] += 1
                st.success(f"✅ Статусът е променен на {count} реда: {bulk_status}")
                st.rerun()
            except Exception as exc:
                st.error(f"Неуспешна масова промяна: {exc}")
                st.stop()

    selected_for_accounting = edited_df[
        edited_df["✅ Избор"] == True
    ].copy()

    edited_data_df = edited_df.drop(
        columns=["✅ Избор", "Празна L", "Празна S"],
        errors="ignore"
    ).copy()

    edited_data_df = edited_data_df.loc[
        :,
        ~edited_data_df.columns.duplicated()
    ].copy()

    # ==================================================
    # COPY SELECTED ROWS TO ACCOUNTING
    # ==================================================

    if st.button("📋 Копирай избраните към Счетоводство"):

        if selected_for_accounting.empty:

            st.warning(
                "Няма маркирани редове за копиране към Счетоводство."
            )

        else:

            accounting_cols = [
                "Вътрешен номер",
                "Активен номер",
                "Difference",
                "№ документа за разлики",
                "Дата на обработка на докумнет",
                "Допълнителен коментар"
            ]

            accounting_rows = selected_for_accounting.copy()

            for col in accounting_cols:
                if col not in accounting_rows.columns:
                    accounting_rows[col] = ""

            accounting_rows = accounting_rows[
                accounting_cols
            ].copy()
            
            diff_num = pd.to_numeric(
                accounting_rows["Difference"]
                .astype(str)
                .str.replace(",", ".", regex=False),
                errors="coerce"
            ).fillna(0)
            
            accounting_rows["Тип операция"] = diff_num.apply(
                lambda x: (
                    "B01-NOT-DELIV-DIRECT"
                    if x < 0
                    else "Прием"
                )
            )
            
            st.session_state.accounting_queue = pd.concat(
                [
                    st.session_state.accounting_queue,
                    accounting_rows
                ],
                ignore_index=True
            )

            st.session_state.accounting_queue = clean_dataframe_as_text(
                st.session_state.accounting_queue
            )

            st.success(
                f"Копирани редове към Счетоводство: {len(accounting_rows)}"
            )

            st.rerun()

    if st.button("📦 Копирай избраните към Доставчик"):

        if selected_for_accounting.empty:

            st.warning(
                "Няма маркирани редове за копиране към Доставчик."
            )

        else:

            supplier_export = pd.DataFrame()

            supplier_export["Supplier"] = (
                selected_for_accounting["Доставчик"]
            )

            supplier_export["Delivery"] = (
                selected_for_accounting["Delivery No"]
            )

            supplier_export["Invoice No."] = (
                selected_for_accounting["Invoice No"]
            )

            supplier_export["Inv.date"] = (
                selected_for_accounting["Invoice Date"]
            )

            supplier_export["Ref. Number SUPPLIER"] = (
                selected_for_accounting["Ref. Number SUPPLIER"]
            )

            supplier_export["QTY invoiced"] = (
                selected_for_accounting["QTY"]
            )

            supplier_export["QTY delivered"] = (
                selected_for_accounting["Received QTY"]
            )

            supplier_export["Difference"] = (
                selected_for_accounting["Difference"]
            )

            diff_num = pd.to_numeric(
                supplier_export["Difference"],
                errors="coerce"
            ).fillna(0)

            supplier_export["Type of Difference"] = diff_num.apply(
                lambda x:
                "short shipment"
                if x < 0
                else "surplus"
                if x > 0
                else ""
            )

            supplier_export["remarks"] = ""

            st.session_state.supplier_queue = pd.concat(
                [
                    st.session_state.supplier_queue,
                    supplier_export
                ],
                ignore_index=True
            )

            st.success(
                f"Копирани редове към Доставчик: {len(supplier_export)}"
            )

            st.rerun()

    # ==================================================
    # AUTO SAVE: update only changed rows/cells by immutable database ID.
    # A filtered editor never replaces the complete database.
    base_editor_df = display_df.copy()
    autosave_df = edited_data_df.copy()
    base_ids = set(base_editor_df["id"].astype(str).map(clean_text))
    edited_ids = set(autosave_df["id"].astype(str).map(clean_text))
    deleted_ids = sorted(x for x in base_ids - edited_ids if x and x not in ("None", "nan"))
    # Hash ignores selection checkboxes and formatting-only differences.
    if dataframe_hash(base_editor_df.reset_index(drop=True)) != dataframe_hash(autosave_df.reset_index(drop=True)):
        st.session_state.undo_stack.append(st.session_state.differences_df.copy())
        st.session_state.redo_stack = []
        try:
            updated_count, inserted_count = save_editor_changes_by_id(base_editor_df, autosave_df)
            deleted_count = delete_differences_by_ids(deleted_ids) if deleted_ids else 0
            # Refresh session data after a successful commit, not before.
            st.session_state.differences_df = load_differences_database()
            st.toast(f"💾 Записано: {updated_count} променени, {inserted_count} нови, {deleted_count} изтрити реда")
            st.rerun()
        except Exception as exc:
            st.error(f"Неуспешен автоматичен запис: {exc}")
            st.stop()
    if filters_active:
        st.caption("Редакциите се записват по ID и при активни филтри. При смяна на статус редът може да изчезне от текущия филтър, но остава в базата.")
    else:
        st.caption("💾 AUTO SAVE: записват се само действително променените клетки.")
    # ==================================================
    # EXPORT / RELOAD
    # ==================================================

    c1, c2, c3 = st.columns([1, 1, 5])

    with c1:
        # Export exactly the rows shown by the current search and filters.
        # Use the edited table so changes visible in the editor are included.
        export_df = edited_data_df.drop(columns=["id"], errors="ignore")
        export_df = export_df.reindex(columns=DIFFERENCES_COLUMNS, fill_value="")
        excel_data = cached_differences_excel(export_df)
        st.download_button(
            "📥 Export Excel",
            data=excel_data,
            file_name="Differences.xlsx",
            mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            key="differences_excel_export"
        )

    with c2:
        if st.button("🔄 Презареди"):
            st.session_state.differences_df = load_differences_database()
            st.rerun()

    # ==================================================
    # PASTE ROWS FROM EXCEL
    # ==================================================

    st.divider()
    st.subheader("📋 Добавяне на редове от Excel")

    paste_text = st.text_area(
        "Постави редове директно от Excel",
        height=150,
        key="excel_paste_area"
    )

    if st.button("➕ Добави редове от Excel"):

        if paste_text.strip():
            rows = []

            for line in paste_text.strip().split("\n"):
                values = line.split("\t")

                row = {
                    col: ""
                    for col in DIFFERENCES_COLUMNS
                }

                # Поддръжка на старите 25/27 и новите 27/29 колони.
                # При 27 колони запазваме стария Excel формат с празни L и S.
                old_columns = [c for c in DIFFERENCES_COLUMNS if c not in (
                    "Намерени БРОЙКИ (след подаването им)", "Подадена информация към дост. за намерени бройки след подаването им (ДАТА)"
                )]
                if len(values) == len(old_columns):
                    pasted_columns = old_columns
                elif len(values) == len(old_columns) + 2:
                    pasted_columns = list(with_display_spacers(pd.DataFrame(columns=old_columns)).columns)
                elif len(values) >= len(DIFFERENCES_COLUMNS) + 2:
                    pasted_columns = list(with_display_spacers(pd.DataFrame(columns=DIFFERENCES_COLUMNS)).columns)
                else:
                    pasted_columns = DIFFERENCES_COLUMNS
                for col, value in zip(pasted_columns, values):
                    if col in row:
                        row[col] = value.strip()

                rows.append(row)

            new_df = pd.DataFrame(rows)

            st.session_state.undo_stack.append(
                st.session_state.differences_df.copy()
            )

            st.session_state.differences_df = pd.concat(
                [
                    st.session_state.differences_df,
                    new_df
                ],
                ignore_index=True
            )

            save_differences_database(
                st.session_state.differences_df
            )

            st.session_state.differences_df = load_differences_database()

            st.success(
                f"Добавени редове: {len(new_df)}"
            )

            st.rerun()

    # ==================================================
    # INSERT ROW BELOW
    # ==================================================

    st.divider()
    st.subheader("➕ Добавяне на празен ред")

    row_count = max(
        1,
        len(st.session_state.differences_df)
    )

    insert_after_row = st.number_input(
        "Добави след ред №",
        min_value=1,
        max_value=row_count,
        value=row_count,
        step=1,
        key="insert_after_row_input"
    )

    if st.button("➕ Вмъкни празен ред"):
        empty_row = pd.DataFrame(
            [
                {
                    col: ""
                    for col in DIFFERENCES_COLUMNS
                }
            ]
        )

        top_part = st.session_state.differences_df.iloc[
            :insert_after_row
        ]

        bottom_part = st.session_state.differences_df.iloc[
            insert_after_row:
        ]

        st.session_state.undo_stack.append(
            st.session_state.differences_df.copy()
        )

        st.session_state.differences_df = pd.concat(
            [
                top_part,
                empty_row,
                bottom_part
            ],
            ignore_index=True
        )

        save_differences_database(
            st.session_state.differences_df
        )

        st.session_state.differences_df = load_differences_database()

        st.success(
            f"Добавен е нов празен ред след ред {insert_after_row}"
        )

        st.rerun()

# ======================================================
# PAGE: NEW CLAIMS
# ======================================================



if st.session_state.page == "Разлики":
    render_differences_fast_selection()

elif st.session_state.page == "New Claims":

    st.markdown('<div class="section-title">➕ НОВИ РАЗЛИКИ / Качване на файл</div>', unsafe_allow_html=True)


    if "claims_upload_nonce" not in st.session_state:
        st.session_state.claims_upload_nonce = 0

    uploader_key = f"new_claims_upload_{st.session_state.claims_upload_nonce}"
    uploaded_claims_file = st.file_uploader(
        "Качи Excel файл с нови разлики",
        type=["xlsx"],
        key=uploader_key
    )

    # Нов файл = нов preview. Старите редове се чистят веднага.
    if uploaded_claims_file is not None:
        current_upload_hash = hashlib.md5(
            uploaded_claims_file.getvalue()
        ).hexdigest()
        if st.session_state.get("active_claims_upload_hash") != current_upload_hash:
            st.session_state.preview_claims_df = pd.DataFrame(
                columns=DIFFERENCES_COLUMNS
            )
            st.session_state.active_claims_upload_hash = current_upload_hash
            st.session_state.pop("claims_duplicate_report", None)

    # Duplicate check is informational only and never changes imported rows.
    def inspect_uploaded_internal_duplicates(file_bytes):
        report = []
        for sheet_name, column in (("Sheet1", "Item No"), ("Разлики", "Вътрешен №")):
            source = pd.read_excel(io.BytesIO(file_bytes), sheet_name=sheet_name,
                                   dtype=object, engine="openpyxl")
            source = normalize_columns(source)
            if column not in source.columns:
                continue
            values = source[column].map(clean_text)
            keys = values.map(normalize_key)
            valid = keys.ne("")
            counts = keys[valid].value_counts()
            for key in counts[counts > 1].index:
                positions = [int(i) + 2 for i in range(len(keys)) if valid.iloc[i] and keys.iloc[i] == key]
                first_value = values.iloc[positions[0] - 2]
                report.append({"Лист": sheet_name, "Вътрешен номер": first_value,
                               "Excel редове": ", ".join(map(str, positions)),
                               "Повторения": len(positions)})
        return report

    c1, c2, c3 = st.columns([1.2, 1.2, 5])

    with c1:
        preview_clicked = st.button("👁️ Прегледай файла")

    with c2:
        confirm_clicked = st.button("✅ Потвърди и добави")

    if uploaded_claims_file is not None and preview_clicked:
        parsed = read_new_claims_upload(uploaded_claims_file)

        if parsed.empty:
            st.error("Не са намерени валидни редове във файла.")
        else:
            st.session_state.preview_claims_df = parsed.copy()
            st.success(
                f"Подготвени редове за добавяне: {len(parsed)}")
            try:
                st.session_state.claims_duplicate_report = inspect_uploaded_internal_duplicates(
                    uploaded_claims_file.getvalue())
            except Exception as exc:
                st.session_state.claims_duplicate_report = None
                st.warning(f"Проверката за дублирани номера не успя: {exc}")   

    if not st.session_state.preview_claims_df.empty:
        duplicate_report = st.session_state.get("claims_duplicate_report")
        if duplicate_report is not None:
            if duplicate_report:
                st.warning(f"⚠️ Открити дублирани вътрешни номера: {len(duplicate_report)}")
                for entry in duplicate_report:
                    st.write(f"**{entry['Лист']}: {entry['Вътрешен номер']}** "
                             f"(редове {entry['Excel редове']}; {entry['Повторения']} повторения)")
            else:
                st.success("✅ Няма дублирани вътрешни номера в Sheet1 и Разлики.")

    preview_df = st.session_state.preview_claims_df.copy()
    preview_df = preview_df.loc[:, ~preview_df.columns.duplicated()].copy()

    if not preview_df.empty:
        st.subheader("Преглед преди добавяне в основния списък")

        st.caption(
            "Тук можеш да направиш последна проверка. След потвърждение редовете ще се добавят в основния списък Разлики."
        )

        edited_preview = st.data_editor(
            preview_df,
            use_container_width=True,
            hide_index=True,
            num_rows="dynamic",
            disabled=["id"],
            column_config={
                "СТАТУС - Попълва се от централата!": st.column_config.SelectboxColumn(
                    "СТАТУС - Попълва се от централата!",
                    options=STATUS_OPTIONS,
                    required=False,
                )
            },
            key=(
                "preview_claims_editor_"
                + str(st.session_state.get("active_claims_upload_hash", "empty"))
            )
        )

        st.session_state.preview_claims_df = edited_preview.copy()

        diff_values = safe_numeric(edited_preview["Difference"]) if "Difference" in edited_preview.columns else pd.Series(dtype=float)

        s1, s2, s3, s4 = st.columns(4)
        s1.metric("Редове за добавяне", len(edited_preview))
        s2.metric("Плюсове", int((diff_values > 0).sum()))
        s3.metric("Минуси", int((diff_values < 0).sum()))
        s4.metric("Нула / празни", int((diff_values == 0).sum()))

    if confirm_clicked:

        preview = st.session_state.preview_claims_df.copy()

        if preview.empty:

            st.error(
                "Няма подготвени редове. Първо натисни 'Прегледай файла'."
            )

        else:

            current = load_differences_database()

            updated = pd.concat(
                [
                    current,
                    preview
                ],
                ignore_index=True
            )

            updated = clean_dataframe_as_text(updated)

            for col in DIFFERENCES_COLUMNS:
                if col not in updated.columns:
                    updated[col] = ""

            if "id" in updated.columns:
                updated = updated[["id"] + DIFFERENCES_COLUMNS]
            else:
                updated = updated[DIFFERENCES_COLUMNS]

            save_differences_database(updated)

            st.session_state.differences_df = (
                load_differences_database()
            )

            st.session_state.preview_claims_df = pd.DataFrame(
                columns=DIFFERENCES_COLUMNS
            )
            st.session_state.pop("active_claims_upload_hash", None)
            st.session_state.pop("claims_duplicate_report", None)
            st.session_state.claims_upload_nonce += 1

            st.success(
                f"Добавени са {len(preview)} реда в основния списък Разлики."
            )

            st.info(
                "Отвори меню 'Разлики', за да ги видиш в основната таблица."
            )

# ======================================================
# PAGE: ACCOUNTING
# ======================================================

elif st.session_state.page == "Счетоводство":

    st.markdown(
        '<div class="section-title">💰 Счетоводство</div>',
        unsafe_allow_html=True
    )

    accounting_columns = [
        "Вътрешен номер",
        "Активен номер",
        "Difference",
        "№ документа за разлики",
        "Дата на обработка на докумнет",
        "Допълнителен коментар",
        "Тип операция"
    ]

    if "accounting_queue" not in st.session_state:
        st.session_state.accounting_queue = pd.DataFrame(
            columns=accounting_columns
        )

    for col in accounting_columns:
        if col not in st.session_state.accounting_queue.columns:
            st.session_state.accounting_queue[col] = ""

    st.session_state.accounting_queue = (
        st.session_state.accounting_queue[
            accounting_columns
        ]
    )

    st.metric(
        "Редове за счетоводство",
        len(st.session_state.accounting_queue)
    )

    st.caption("Списъкът се изчиства автоматично при напускане на този раздел.")

    with st.container():

        accounting_excel = io.BytesIO()

        with pd.ExcelWriter(
            accounting_excel,
            engine="openpyxl"
        ) as writer:

            st.session_state.accounting_queue.to_excel(
                writer,
                index=False,
                sheet_name="Accounting"
            )

        st.download_button(
            "📥 Export Excel",
            data=accounting_excel.getvalue(),
            file_name="Accounting.xlsx",
            mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            key="accounting_selected_export"
        )

    edited_accounting = st.data_editor(
        st.session_state.accounting_queue,
        use_container_width=True,
        hide_index=True,
        num_rows="dynamic",
        column_config={
            "Тип операция":
            st.column_config.SelectboxColumn(
                "Тип операция",
                options=[
                    "Прием",
                    "B01-NOT-DELIV-DIRECT"
                ],
                required=False
            )
        },
        key="accounting_queue_editor"
    )

    st.session_state.accounting_queue = edited_accounting.copy()

    if not st.session_state.accounting_queue.empty:

        copy_text = st.session_state.accounting_queue.to_csv(
            index=False,
            sep="\t"
        )

        st.text_area(
            "Готов текст за копиране към счетоводство",
            value=copy_text,
            height=240,
            key="accounting_selected_copy_text"
        )
    # Accounting email template: clipboard only, based on the current edited queue.
    if not edited_accounting.empty:
        import streamlit.components.v1 as components
        import json
        accounting_labels = ["Вътр.№", "Активен №", "К-во", "Документ №", "Дата на док.", "клетка"]
        accounting_fields = [
            "Вътрешен номер", "Активен номер", "Difference",
            "№ документа за разлики", "Дата на обработка на докумнет",
            "Тип операция",
        ]
        # The editor stores a different source spelling for the document date.
        accounting_fields[4] = "Дата на обработка на документ"
        if accounting_fields[4] not in edited_accounting.columns:
            accounting_fields[4] = "Дата на обработка на докумнет"
        accounting_fields[4] = next((c for c in edited_accounting.columns if c.startswith("Дата на обработка")), accounting_fields[4])
        head_style = "background:#2f3b2c;color:#ffffff;border:1px solid #a0a0a0;padding:7px;font-weight:bold;text-align:center;"
        cell_style = "border:1px solid #999;padding:5px 7px;color:#222;background:#fff;"
        th = "".join(f'<th style="{head_style}">{html.escape(label)}</th>' for label in accounting_labels)
        rows_html = []
        for _, record in edited_accounting.iterrows():
            cells = []
            for field in accounting_fields:
                value = clean_text(record.get(field, ""))
                style = cell_style
                if field == "Difference":
                    try:
                        n = float(value.replace(" ", "").replace(",", "."))
                        if n < 0:
                            style += "color:#d04b2b;font-weight:bold;"
                        elif n > 0:
                            style += "color:#16823b;font-weight:bold;"
                    except ValueError:
                        pass
                cells.append(f'<td style="{style}">{html.escape(value) or "&nbsp;"}</td>')
            rows_html.append("<tr>" + "".join(cells) + "</tr>")
        accounting_mail_html = (
            '<div style="font-family:Arial,sans-serif;font-size:15px;line-height:1.6;color:#222;background:#fff;">'
            '<p>Здравейте,</p><br>'
            '<p>Приемът по приложеното/ите дебитно известие/я за подадени от нас разлики е направен.<br>'
            'Прилагам кредитно/и известие/я.<br>'
            'Подробни данни ще намерите във файла:<br>'
            'Inter Cars S.A\\IC BG Intranet - Differences 2027</p><br>'
            '<table cellpadding="0" cellspacing="0" style="border-collapse:collapse;font-family:Arial,sans-serif;font-size:13px;">'
            '<thead><tr>' + th + '</tr></thead><tbody>' + "".join(rows_html) + '</tbody></table></div>'
        )
        st.markdown("#### 📋 Копирай оформеното писмо към Счетоводство")
        preview = '<!doctype html><html><head><meta charset="utf-8"></head><body style="padding:12px;background:#fff;">' + accounting_mail_html + '</body></html>'
        components.html(preview, height=min(800, 310 + 35 * len(edited_accounting)), scrolling=True)
        copy_markup = '''<div style="font-family:Arial,sans-serif;">
          <button type="button" id="copy-accounting" style="padding:12px 18px;cursor:pointer;">📋 Копирай текста и таблицата</button>
          <span id="accounting-result" role="status" style="margin-left:12px;"></span></div>
          <script>
          const richHtml = PAYLOAD;
          document.getElementById('copy-accounting').addEventListener('click', async () => {
            const status = document.getElementById('accounting-result');
            try {
              if (!navigator.clipboard || !window.ClipboardItem) throw new Error('Clipboard API unavailable');
              const plain = new DOMParser().parseFromString(richHtml, 'text/html').body.textContent;
              await navigator.clipboard.write([new ClipboardItem({
                'text/html': new Blob([richHtml], {type:'text/html'}),
                'text/plain': new Blob([plain], {type:'text/plain'})
              })]);
              status.textContent = '✅ Копирано! Постави в Outlook с Ctrl+V.';
            } catch (e) {
              status.textContent = '⚠️ Браузърът блокира копирането.';
            }
          });
          </script>'''.replace('PAYLOAD', json.dumps(accounting_mail_html, ensure_ascii=False))
        components.html(copy_markup, height=85)

# ======================================================
# PAGE: SUPPLIER
# ======================================================

elif st.session_state.page == "Към Доставчик":

    st.markdown(
        '<div class="section-title">📦 Към Доставчик</div>',
        unsafe_allow_html=True
    )

    supplier_columns = [
        "Supplier",
        "Delivery",
        "Invoice No.",
        "Inv.date",
        "Ref. Number SUPPLIER",
        "QTY invoiced",
        "QTY delivered",
        "Difference",
        "Type of Difference",
        "remarks"
    ]

    if "supplier_queue" not in st.session_state:
        st.session_state.supplier_queue = pd.DataFrame(
            columns=supplier_columns
        )

    st.metric(
        "Редове за доставчик",
        len(st.session_state.supplier_queue)
    )

    st.caption("Списъкът се изчиства автоматично при напускане на този раздел.")

    with st.container():

        supplier_excel = io.BytesIO()

        with pd.ExcelWriter(
            supplier_excel,
            engine="openpyxl"
        ) as writer:

            st.session_state.supplier_queue.to_excel(
                writer,
                index=False,
                sheet_name="Supplier"
            )

        st.download_button(
            "📥 Export Excel",
            data=supplier_excel.getvalue(),
            file_name="Supplier_Claim.xlsx",
            mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        )

    edited_supplier = st.data_editor(
        st.session_state.supplier_queue,
        use_container_width=True,
        hide_index=True,
        num_rows="dynamic",
        key="supplier_queue_editor"
    )

    st.session_state.supplier_queue = edited_supplier.copy()

    # Supplier email: keep the existing mailto workflow, but copy a real
    # formatted HTML table separately. No Graph credentials or mail sending.
    from urllib.parse import quote as url_quote
    import streamlit.components.v1 as components

    def build_supplier_email_html(rows):
        columns = list(supplier_columns)
        rows = rows.reindex(columns=columns, fill_value="").fillna("")
        head_style = ("background-color:#6b554b;color:#ffffff;border:1px solid #c9c9c9;"
                      "padding:7px 6px;font-family:Arial,sans-serif;font-size:12px;"
                      "font-weight:bold;text-align:center;")
        cell_style = ("border:1px solid #a9a9a9;padding:6px 5px;"
                      "font-family:Arial,sans-serif;font-size:12px;"
                      "color:#222222;background-color:#ffffff;")
        header = "".join(f'<th style="{head_style}">{html.escape(str(col))}</th>' for col in columns)
        body_rows = []
        for _, row in rows.iterrows():
            cells = "".join(
                f'<td style="{cell_style}">{html.escape(clean_text(row[col])) or "&nbsp;"}</td>'
                for col in columns
            )
            body_rows.append("<tr>" + cells + "</tr>")
        table = (
            '<table cellpadding="0" cellspacing="0" style="border-collapse:collapse;'
            'width:100%;font-family:Arial,sans-serif;table-layout:auto;">'
            '<thead><tr><th colspan="' + str(len(columns)) + '" style="background-color:#6b554b;'
            'color:#ffffff;border:1px solid #c9c9c9;padding:12px;font-size:15px;'
            'text-align:center;">INTER CARS BULGARIA CLAIM FORM - DELIVERY DISCREPANCIES'
            '</th></tr><tr>' + header + '</tr></thead><tbody>'
            + "".join(body_rows) + '</tbody></table>'
        )
        return (
            '<div style="font-family:Arial,sans-serif;font-size:14px;line-height:1.6;'
            'color:#222222;background:#ffffff;">'
            '<p>Hello,</p><br>'
            '<p><strong>Please find below the identified logistics discrepancies related to '
            'the invoices indicated in the table. We would appreciate your review.</strong></p>'
            '<br>' + table + '<br><br>'
            '<p>In case of short shipment, please proceed with issuing a credit note.<br>'
            'In case of over shipment we request a debit note, unless otherwise specified.</p>'
            '</div>'
        )

    st.markdown("#### 📋 Копирай оформеното писмо и таблицата")
    if edited_supplier.empty:
        st.caption("Първо добави редове към доставчик.")
    else:
        supplier_email_html = build_supplier_email_html(edited_supplier)
        st.markdown("**Преглед на оформеното писмо**")
        # Use the same HTML for preview, clipboard and downloadable fallback.
        preview_document = (
            '<!doctype html><html><head><meta charset="utf-8"></head>'
            '<body style="background:white;padding:12px;">'
            + supplier_email_html + '</body></html>'
        )
        components.html(preview_document, height=min(800, 410 + 36 * len(edited_supplier)), scrolling=True)

        # A sandboxed iframe can be denied clipboard access by browser policy.
        # Provide a downloadable HTML fallback so formatted content is never lost.
        clipboard_payload = __import__("json").dumps(supplier_email_html, ensure_ascii=False)
        copy_ui = '''<div style="font-family:Arial,sans-serif;">
          <button id="copy-mail" type="button" style="padding:12px 18px;cursor:pointer;"
          >📋 Копирай оформеното писмо и таблицата</button>
          <span id="copy-result" role="status" style="margin-left:12px;"></span>
          </div><script>
          const richHtml = PAYLOAD;
          document.getElementById('copy-mail').addEventListener('click', async () => {
            const status = document.getElementById('copy-result');
            try {
              if (!navigator.clipboard || !window.ClipboardItem) throw new Error('Clipboard API unavailable');
              const item = new ClipboardItem({
                'text/html': new Blob([richHtml], {type:'text/html'}),
                'text/plain': new Blob([new DOMParser().parseFromString(richHtml,'text/html').body.textContent], {type:'text/plain'})
              });
              await navigator.clipboard.write([item]);
              status.textContent = '✅ Копирано! Постави в Outlook с Ctrl+V.';
            } catch (e) {
              status.textContent = '⚠️ Браузърът блокира копирането. Използвай HTML файла отдолу.';
            }
          });
          </script>'''.replace('PAYLOAD', clipboard_payload)
        components.html(copy_ui, height=85)
# ======================================================
# PAGE: ADMIN
# ======================================================

elif st.session_state.page == "Админ":

    st.markdown(
        '<div class="section-title">⚙️ Администрация</div>',
        unsafe_allow_html=True
    )

    # View configuration is restricted to the Administration page.
    view_expander_space, view_expander_col = st.columns([1, 4])
    with view_expander_col:
        with st.expander("👁️ Запазени изгледи / view dif doc", expanded=False):
            try:
                saved_config = load_saved_view("view dif doc")
                if saved_config is None:
                    saved_config = {"columns": DIF_DOC_COLUMNS, "filters": DIF_DOC_FILTERS}
                    save_named_view("view dif doc", saved_config)
            except Exception as exc:
                saved_config = None
                st.warning(f"Изгледът не може да се зареди от базата: {exc}")
            if st.session_state.get("dif_doc_reset_multiselect"):
                st.session_state.pop("dif_doc_columns_editor", None)
                st.session_state.pop("dif_doc_reset_multiselect", None)
            view_columns = st.multiselect(
                "Колони за view dif doc",
                options=["✅ Избор"] + list(with_display_spacers(st.session_state.differences_df).columns),
                default=[c for c in (saved_config or {}).get("columns", DIF_DOC_COLUMNS) if c in ["✅ Избор"] + list(with_display_spacers(st.session_state.differences_df).columns)],
                key="dif_doc_columns_editor",
            )
            # Explicit pixel widths are supported by Streamlit; drag widths cannot
            # be read back from st.data_editor. Store them in the saved view JSON.
            st.markdown("**📐 Размери на колоните**")
            width_options = list(dict.fromkeys(["✅ Избор", "id"] + DIFFERENCES_COLUMNS + list(DISPLAY_SPACERS.values())))
            saved_widths = (saved_config or {}).get("widths", {})
            width_choice = st.selectbox("Колона за оразмеряване", width_options, key="dif_doc_width_choice")
            current_width = int(saved_widths.get(width_choice, 80))
            width_value = st.number_input(
                "Ширина (пиксели)", min_value=65, max_value=900,
                value=max(65, min(900, current_width)), step=10,
                key="dif_doc_width_pixels_" + width_choice,
            )
            if st.button("💾 Запази размерите", key="dif_doc_save_width"):
                try:
                    cfg = load_saved_view("view dif doc") or {"columns": view_columns, "filters": DIF_DOC_FILTERS}
                    widths = dict(cfg.get("widths", {}))
                    widths[width_choice] = int(width_value)
                    cfg["widths"] = widths
                    save_named_view("view dif doc", cfg)
                    st.success(f"Запазена ширина за {width_choice}: {width_value} px")
                    st.rerun()
                except Exception as exc:
                    st.error(f"Неуспешен запис на размерите: {exc}")
            if st.button("📏 Всички колони на 80 px", key="dif_doc_all_width_80"):
                try:
                    cfg = load_saved_view("view dif doc") or {"columns": view_columns, "filters": DIF_DOC_FILTERS}
                    cfg["widths"] = {col: 80 for col in width_options}
                    save_named_view("view dif doc", cfg)
                    for key in list(st.session_state):
                        if key.startswith("dif_doc_width_pixels_"):
                            del st.session_state[key]
                    st.success("Всички колони са запазени с ширина 80 px.")
                    st.rerun()
                except Exception as exc:
                    st.error(f"Неуспешен запис: {exc}")
            vc1, vc2, vc3 = st.columns(3)
            with vc1:
                if st.button("💾 Запази view dif doc", key="save_dif_doc"):
                    cfg = {"columns": view_columns, "filters": {k: st.session_state.get(k, v) for k, v in DIF_DOC_FILTERS.items()}, "widths": (saved_config or {}).get("widths", {})}
                    try:
                        save_named_view("view dif doc", cfg)
                        st.session_state["dif_doc_reset_multiselect"] = True
                        st.success("Изгледът е запазен в базата. Натисни „Отвори view dif doc“ за преглед и редакция.")
                    except Exception as exc:
                        st.error(f"Грешка при запис: {exc}")

    st.subheader("🔄 Обнови Cross Reference")
    st.caption("Попълва само празни Ref. Number SUPPLIER в PostgreSQL по Вътрешен номер + Vendor No. Съществуващите стойности, включително ръчните, не се променят. Нееднозначните съвпадения се пропускат.")
    if st.button("🔄 Обнови Cross Reference", key="admin_refresh_cross_refs"):
        try:
            with st.spinner("Проверявам справочниците и попълвам празните номера..."):
                count, unmatched, ambiguous, files = refresh_missing_cross_references()
            st.success(f"Попълнени липсващи номера: {count}. Без еднозначно съвпадение: {unmatched}.")
            st.caption("Прочетени файлове: " + ", ".join(files) + f" | Нееднозначни комбинации: {ambiguous}")
        except Exception as exc:
            st.error(f"Обновяването е прекратено: {exc}")
    st.divider()

    st.subheader("💾 Backup на Разлики")
    backup_check_df = load_differences_database()
    csv_check_df = read_differences_csv_backup()

    bkp1, bkp2, bkp3 = st.columns(3)

    with bkp1:
        st.metric(
            "Редове в базата",
            len(backup_check_df)
        )

    with bkp2:
        st.metric(
            "CSV backup редове",
            len(csv_check_df)
        )

    with bkp3:
        st.metric(
            "SQLite файл",
            "Да" if os.path.exists(DB_FILE) else "Не"
        )

    st.caption(
        f"SQLite: {DB_FILE} | CSV: {DIFFERENCES_DB_FILE} | Backup: {DIFFERENCES_BACKUP_FILE}"
    )


    backup_excel = io.BytesIO()

    export_df = load_differences_database()

    if "id" in export_df.columns:
        export_df = export_df.drop(
            columns=["id"]
        )

    with pd.ExcelWriter(
        backup_excel,
        engine="openpyxl"
    ) as writer:

        export_df.to_excel(
            writer,
            index=False,
            sheet_name="Differences"
        )

    st.download_button(
        "📥 Свали пълен Backup",
        data=backup_excel.getvalue(),
        file_name=f"Differences_Backup_{datetime.now().strftime('%Y%m%d')}.xlsx",
        mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    )

    st.subheader("Файлове в проекта")

    files_df = pd.DataFrame(
        {
            "Файл": os.listdir(".")
        }
    )

    st.dataframe(
        files_df,
        use_container_width=True,
        hide_index=True
    )
    # ======================================
    # SQLITE CHECK
    # ======================================

    if st.button("🔍 Провери SQLite структура"):

        try:
            conn = get_connection()

            info = pd.read_sql(
                "PRAGMA table_info(differences)",
                conn
            )

            conn.close()

            st.dataframe(
                info,
                use_container_width=True,
                hide_index=True
            )

        except Exception as e:
            st.error(
                str(e)
            )

    # ======================================
    # SQLITE ID MIGRATION
    # ======================================

    if st.button("🧱 Добави ID към SQLite"):

        result = migrate_sqlite_add_id()

        if "Грешка" in result:
            st.error(
                result
            )
        else:
            st.success(
                result
            )

    st.subheader("Ръчно добавяне в Master Database")

    manual = st.data_editor(
        pd.DataFrame(
            columns=MASTER_REQUIRED_COLUMNS
        ),
        use_container_width=True,
        hide_index=True,
        num_rows="dynamic",
        key="manual_master_add"
    )

    if st.button("➕ Добави към Master Database"):

        if manual.empty:
            st.warning(
                "Няма въведени редове."
            )

        else:
            current_master = load_master_database()

            updated_master = pd.concat(
                [
                    current_master,
                    manual
                ],
                ignore_index=True
            )

            updated_master = clean_dataframe_as_text(
                updated_master
            )

            updated_master["_key_internal"] = updated_master[
                "Вътрешен номер"
            ].map(
                normalize_key
            )

            updated_master["_key_active"] = updated_master[
                "Активен номер"
            ].map(
                normalize_key
            )

            updated_master["_dedupe_key"] = (
                updated_master["_key_internal"]
                + "||"
                + updated_master["_key_active"]
            )

            updated_master = updated_master.drop_duplicates(
                subset=["_dedupe_key"],
                keep="first"
            )

            updated_master = updated_master.drop(
                columns=[
                    "_key_internal",
                    "_key_active",
                    "_dedupe_key"
                ]
            )

            save_master_database(
                updated_master
            )

            st.session_state.master_df = updated_master

            st.success(
                "Ръчно добавените редове са записани в Master Database."
            )

    st.divider()

    danger = st.checkbox(
        "Покажи опасни действия"
    )

    if danger:

        c1, c2 = st.columns(2)

        with c1:
            if st.button("🧹 Изчисти основния списък Разлики"):

                conn = get_connection()
                cursor = conn.cursor()

                cursor.execute(
                    "DELETE FROM differences"
                )

                conn.commit()

                try:
                    backup_df = pd.read_sql(
                        "SELECT * FROM differences",
                        conn
                    )

                    write_differences_csv_backups(backup_df)

                except Exception:
                    pass

                conn.close()

                st.session_state.differences_df = load_differences_database()

                st.success(
                    "Основният списък е изчистен."
                )

                st.rerun()

        with c2:
            if st.button("🧹 Изтрий Master Database и пресъздай"):

                if os.path.exists(MASTER_DB_FILE):
                    os.remove(
                        MASTER_DB_FILE
                    )

                new_master, source_log = build_master_database_from_excels()

                save_master_database(
                    new_master
                )

                st.session_state.master_df = new_master

                st.success(
                    "Master Database е пресъздадена."
                )

                if source_log:
                    st.caption(
                        "Източници: " + " | ".join(source_log)
                    )


    # Последна настройка в съществуващия Админ панел.
    st.divider()
    st.subheader("🎉 Празнични ефекти")
    try:
        active_effect=difference_holiday_setting()
        effect_keys=list(DIFF_HOLIDAYS)
        chosen_effect=st.radio(
            "Избери празнична анимация",
            effect_keys,
            index=effect_keys.index(active_effect),
            format_func=lambda item:DIFF_HOLIDAYS[item],
            key="difference_holiday_radio",
        )
        if st.button("💾 Запази празничния ефект",key="difference_holiday_save"):
            difference_holiday_setting(chosen_effect)
            st.success("Празничният ефект е запазен за всички потребители.")
            st.rerun()
        st.caption("Анимацията се изпълнява два пъти и не пречи на работата с разликите.")
    except Exception as exc:
        st.error(f"Празничните настройки не са достъпни: {exc}")

# ======================================================
# PAGE: STATISTICS
# ======================================================

elif st.session_state.page == "📊 Статистика":

    st.markdown(
        '<div class="section-title">📊 Статистика</div>',
        unsafe_allow_html=True
    )

    # ==================================================
    # INIT STATISTICS SUBPAGE
    # ==================================================

    if "statistics_tab" not in st.session_state:
        st.session_state.statistics_tab = "Бутон 1"

    # ==================================================
    # MAIN STATISTICS
    # ==================================================

    total_rows = len(
        differences_df
    )

    if "Difference" in differences_df.columns:
        diff_num = safe_numeric(
            differences_df["Difference"]
        )

        plus_rows = int(
            (diff_num > 0).sum()
        )

        minus_rows = int(
            (diff_num < 0).sum()
        )

    else:
        plus_rows = 0
        minus_rows = 0

    if "СТАТУС - Попълва се от централата!" in differences_df.columns:

        open_rows = int(
            differences_df["СТАТУС - Попълва се от централата!"]
            .astype(str)
            .str.lower()
            .isin(
                [
                    "",
                    "нова",
                    "подадена",
                    "чака отговор",
                    "обработва се"
                ]
            )
            .sum()
        )

    else:
        open_rows = 0

    k1, k2, k3, k4 = st.columns(4)

    k1.metric(
        "Всички разлики",
        total_rows
    )

    k2.metric(
        "Плюсове",
        plus_rows
    )

    k3.metric(
        "Минуси",
        minus_rows
    )

    k4.metric(
        "Отворени",
        open_rows
    )

    st.divider()

    # ==================================================
    # STATISTICS BUTTON MENU
    # ==================================================

    b1, b2, b3, b4 = st.columns(4)

    with b1:
        if st.button(
            "📊 Бутон 1",
            key="statistics_button_1",
            use_container_width=True
        ):
            st.session_state.statistics_tab = "Бутон 1"
            st.rerun()

    with b2:
        if st.button(
            "📈 Бутон 2",
            key="statistics_button_2",
            use_container_width=True
        ):
            st.session_state.statistics_tab = "Бутон 2"
            st.rerun()

    with b3:
        if st.button(
            "📉 Бутон 3",
            key="statistics_button_3",
            use_container_width=True
        ):
            st.session_state.statistics_tab = "Бутон 3"
            st.rerun()

    with b4:
        if st.button(
            "🏢 Бутон 4",
            key="statistics_button_4",
            use_container_width=True
        ):
            st.session_state.statistics_tab = "Бутон 4"
            st.rerun()

    st.divider()

         # ==================================================
    # BUTTON 1 CONTENT
    # ==================================================

    if st.session_state.statistics_tab == "Бутон 1":

        st.subheader(
            "📊 Стойност тотал от Нави по тип разлика"
        )

        c1, c2 = st.columns(2)

        with c1:
            selected_month = st.selectbox(
                "Месец",
                [
                    "Всички",
                    "01",
                    "02",
                    "03",
                    "04",
                    "05",
                    "06",
                    "07",
                    "08",
                    "09",
                    "10",
                    "11",
                    "12"
                ],
                key="stats_month"
            )

        with c2:
            selected_year = st.selectbox(
                "Година",
                [
                    "Всички",
                    "2024",
                    "2025",
                    "2026",
                    "2027"
                ],
                key="stats_year"
            )

        if (
            "Difference" in differences_df.columns
            and "Стойност тотал от Нави" in differences_df.columns
            and "Дата на подаване" in differences_df.columns
            and not differences_df.empty
        ):

            stat_df = differences_df.copy()

            date_parts = (
                stat_df["Дата на подаване"]
                .astype(str)
                .str.split(".", expand=True)
            )

            if len(date_parts.columns) >= 3:

                stat_df["MONTH"] = date_parts[1]
                stat_df["YEAR"] = date_parts[2]

                if selected_month != "Всички":
                    stat_df = stat_df[
                        stat_df["MONTH"] == selected_month
                    ]

                if selected_year != "Всички":
                    stat_df = stat_df[
                        stat_df["YEAR"] == selected_year
                    ]

            difference_num = safe_numeric(
                stat_df["Difference"]
            )

            value_num = safe_numeric(
                stat_df["Стойност тотал от Нави"]
            )

            total_plus_value = float(
                value_num[difference_num > 0].sum()
            )

            total_minus_value = float(
                value_num[difference_num < 0].sum()
            )

            m1, m2 = st.columns(2)

            with m1:
                st.metric(
                    "Обща стойност плюсове",
                    f"{total_plus_value:,.2f}".replace(",", " ")
                )

            with m2:
                st.metric(
                    "Обща стойност минуси",
                    f"{total_minus_value:,.2f}".replace(",", " ")
                )

            chart_df = pd.DataFrame(
                {
                    "Стойност": [
                        total_minus_value,
                        total_plus_value
                    ]
                },
                index=[
                    "Минуси",
                    "Плюсове"
                ]
            )

            st.bar_chart(
                chart_df,
                height=500
            )

        else:

            st.info(
                "Няма достатъчно данни за статистика."
            )
    # ==================================================
    # BUTTON 2 CONTENT
    # ==================================================

    elif st.session_state.statistics_tab == "Бутон 2":

        st.subheader("📈 Бутон 2")

        st.info(
            "Тук ще добавим втората конкретна статистика."
        )

    # ==================================================
    # BUTTON 3 CONTENT
    # ==================================================

    elif st.session_state.statistics_tab == "Бутон 3":

        st.subheader("📉 Бутон 3")

        st.info(
            "Тук ще добавим третата конкретна статистика."
        )

    # ==================================================
    # BUTTON 4 CONTENT
    # ==================================================

    elif st.session_state.statistics_tab == "Бутон 4":

        st.subheader(
            "Разлики по доставчик"
        )

        if "Vendor No" in differences_df.columns and not differences_df.empty:

            vendor_stats = (
                differences_df.groupby("Vendor No")
                .size()
                .reset_index(name="Брой")
                .sort_values("Брой", ascending=False)
            )

            st.dataframe(
                vendor_stats,
                use_container_width=True,
                hide_index=True
            )
        else:
            st.info(
                "Няма данни за статистика по доставчик."
            )

# ======================================================
# FOOTER
# ======================================================

st.markdown("---")

st.markdown(
    """
    <div class="small-muted">
    Differences Portal Inter Cars · v2 · Master Database + Upload New Claims + Accounting Export
    </div>
    """,
    unsafe_allow_html=True
)
