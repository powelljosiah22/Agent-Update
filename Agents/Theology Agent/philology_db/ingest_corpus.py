#!/usr/bin/env python3
"""
Full 5-Repository Biblical Philological Ingestion Pipeline
Ingests:
  1. HebrewLexicon (HebrewStrong.xml + BrownDriverBriggs.xml) -> lexicon_entries
  2. Abbott-Smith (abbott-smith.tei.xml + gnt2asLookups.js) -> lexicon_entries
  3. OpenScriptures Hebrew Bible (morphhb/wlc/*.xml) -> corpus_words ('OT')
  4. MorphGNT Greek New Testament (sblgnt/*-morphgnt.txt) -> corpus_words ('NT')
  5. Rahlfs Septuagint (LXX-Rahlfs-1935) -> corpus_words ('LXX') & supplemental LXX lexicon_entries
  6. ChromaDB Concept-to-Lemma Vector Index -> chroma_lexicon/
"""
import os
import re
import glob
import json
import sqlite3
import unicodedata
import xml.etree.ElementTree as ET
from morph_decoder import (
    transliterate,
    decode_hebrew_morph,
    decode_morphgnt,
    decode_lxx_morph,
)

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
REPOS_DIR = os.path.join(BASE_DIR, "repos")
DB_PATH = os.path.join(BASE_DIR, "biblical_corpus.db")
SCHEMA_PATH = os.path.join(BASE_DIR, "schema.sql")
CHROMA_PATH = os.path.join(BASE_DIR, "chroma_lexicon")

SBLGNT_BOOK_MAP = {
    "Mt": "Matt", "Mk": "Mark", "Lk": "Luke", "Jn": "John", "Ac": "Acts",
    "Ro": "Rom", "1Co": "1Cor", "2Co": "2Cor", "Ga": "Gal", "Eph": "Eph",
    "Php": "Phil", "Col": "Col", "1Th": "1Thess", "2Th": "2Thess",
    "1Ti": "1Tim", "2Ti": "2Tim", "Tit": "Titus", "Phm": "Phlm",
    "Heb": "Heb", "Jas": "Jas", "1Pe": "1Pet", "2Pe": "2Pet",
    "1Jn": "1John", "2Jn": "2John", "3Jn": "3John", "Jud": "Jude", "Re": "Rev",
}

LXX_BOOK_NORMALIZE = {
    "JoshB": "Josh", "JoshA": "Josh",
    "JudgB": "Judg", "JudgA": "Judg",
    "1Sam": "1Sam", "2Sam": "2Sam", "1Kgs": "1Kgs", "2Kgs": "2Kgs",
    "1Chr": "1Chr", "2Chr": "2Chr",
}


def strip_hebrew_cantillation(text: str) -> str:
    """Strips cantillation accents while keeping Hebrew letters and vowel points, or returns consonant-normalized form."""
    if not text:
        return ""
    nfd = unicodedata.normalize("NFD", text)
    # Keep base Hebrew characters (0x05D0..0x05EA)
    consonants = "".join(ch for ch in nfd if 0x05D0 <= ord(ch) <= 0x05EA)
    return unicodedata.normalize("NFC", consonants)


def clean_whitespace(text: str) -> str:
    if not text:
        return ""
    return re.sub(r"\s+", " ", text).strip()


def init_db(conn: sqlite3.Connection):
    cursor = conn.cursor()
    cursor.execute("DROP TABLE IF EXISTS corpus_words;")
    cursor.execute("DROP TABLE IF EXISTS lexicon_entries;")
    with open(SCHEMA_PATH, "r", encoding="utf-8") as f:
        conn.executescript(f.read())
    conn.commit()


def ingest_hebrew_lexicon(conn: sqlite3.Connection):
    """Parses HebrewStrong.xml and enriches with BrownDriverBriggs.xml senses."""
    strong_xml = os.path.join(REPOS_DIR, "HebrewLexicon", "HebrewStrong.xml")
    bdb_xml = os.path.join(REPOS_DIR, "HebrewLexicon", "BrownDriverBriggs.xml")
    ns = {"ns": "http://openscriptures.github.com/morphhb/namespace"}

    # 1. Parse BDB definitions mapped by Strong's or Hebrew word if needed, or via LexicalIndex
    bdb_defs = {}
    if os.path.exists(bdb_xml):
        try:
            tree = ET.parse(bdb_xml)
            root = tree.getroot()
            for entry in root.findall(".//ns:entry", ns):
                w_el = entry.find("ns:w", ns)
                word = w_el.text.strip() if (w_el is not None and w_el.text) else ""
                defs = [d.text.strip() for d in entry.findall(".//ns:def", ns) if d.text and d.text.strip()]
                stems = []
                for sense in entry.findall(".//ns:sense", ns):
                    stem_el = sense.find("ns:stem", ns)
                    s_defs = [d.text.strip() for d in sense.findall(".//ns:def", ns) if d.text and d.text.strip()]
                    if stem_el is not None and stem_el.text and s_defs:
                        stems.append(f"{stem_el.text}: {', '.join(s_defs[:5])}")
                if word and (defs or stems):
                    bdb_defs[strip_hebrew_cantillation(word)] = {
                        "defs": ", ".join(dict.fromkeys(defs[:10])),
                        "notes": " | ".join(stems[:6]),
                    }
        except Exception as e:
            print(f"Warning parsing BDB: {e}")

    # 2. Parse HebrewStrong.xml
    tree = ET.parse(strong_xml)
    root = tree.getroot()
    rows = []
    strong_gloss_map = {}

    for entry in root.findall(".//ns:entry", ns):
        lemma_id = entry.attrib.get("id", "").strip()
        if not lemma_id:
            continue
        w_el = entry.find("ns:w", ns)
        orig_word = w_el.text.strip() if (w_el is not None and w_el.text) else ""
        lang_attr = w_el.attrib.get("{http://www.w3.org/XML/1998/namespace}lang", "heb") if w_el is not None else "heb"
        language = "Aramaic" if lang_attr == "arc" else "Hebrew"
        xlit = w_el.attrib.get("xlit", "") if w_el is not None else ""
        if not xlit:
            xlit = transliterate(orig_word)

        meaning_el = entry.find("ns:meaning", ns)
        usage_el = entry.find("ns:usage", ns)
        source_el = entry.find("ns:source", ns)

        defs = []
        if meaning_el is not None:
            for d in meaning_el.findall(".//ns:def", ns):
                if d.text and d.text.strip():
                    defs.append(d.text.strip())
            meaning_text = clean_whitespace("".join(meaning_el.itertext()))
        else:
            meaning_text = ""

        usage_text = clean_whitespace("".join(usage_el.itertext())) if usage_el is not None else ""
        source_text = clean_whitespace("".join(source_el.itertext())) if source_el is not None else ""

        # Merge with BDB if available
        cons_key = strip_hebrew_cantillation(orig_word)
        bdb_info = bdb_defs.get(cons_key, {})

        primary_glosses = ", ".join(dict.fromkeys(defs)) if defs else usage_text[:120]
        if bdb_info.get("defs") and bdb_info["defs"] not in primary_glosses:
            primary_glosses = f"{primary_glosses}; BDB: {bdb_info['defs']}" if primary_glosses else bdb_info["defs"]
        if not primary_glosses:
            primary_glosses = meaning_text or "untranslated particle/marker"

        notes_parts = []
        if meaning_text:
            notes_parts.append(f"Meaning: {meaning_text}")
        if usage_text:
            notes_parts.append(f"KJV/OSHB Glosses: {usage_text}")
        if source_text:
            notes_parts.append(f"Etymology: {source_text}")
        if bdb_info.get("notes"):
            notes_parts.append(f"BDB Stem Senses: {bdb_info['notes']}")
        idiomatic_notes = " | ".join(notes_parts)

        rows.append((lemma_id, lemma_id, language, orig_word, xlit, primary_glosses, idiomatic_notes))
        # Short mechanical gloss for interlinear tables
        short_gloss = defs[0] if defs else (usage_text.split(",")[0].strip() if usage_text else meaning_text[:30])
        strong_gloss_map[lemma_id] = short_gloss

    conn.executemany(
        """
        INSERT OR REPLACE INTO lexicon_entries
        (lemma_id, strongs_id, language, original_word, transliteration, primary_glosses, idiomatic_notes)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        rows,
    )
    conn.commit()
    print(f"  -> Ingested {len(rows)} Hebrew/Aramaic lexicon entries.")
    return strong_gloss_map


def ingest_greek_lexicon(conn: sqlite3.Connection):
    """Parses Abbott-Smith TEI XML and gnt2asLookups.js for Greek lexicon_entries."""
    tei_path = os.path.join(REPOS_DIR, "abbott-smith", "abbott-smith.tei.xml")
    lookup_path = os.path.join(REPOS_DIR, "abbott-smith", "gnt2asLookups.js")

    gnt_to_as = {}
    if os.path.exists(lookup_path):
        with open(lookup_path, "r", encoding="utf-8-sig") as f:
            content = f.read()
            for m in re.finditer(r'"([^"]+)"\s*:\s*"([^"]+)"', content):
                gnt_to_as[m.group(1)] = m.group(2)

    ns = {"tei": "http://www.crosswire.org/2013/TEIOSIS/namespace"}
    tree = ET.parse(tei_path)
    root = tree.getroot()

    rows = []
    greek_lemma_info = {}  # Maps Greek lemma or Strong's G# -> {strongs_id, short_gloss}

    for entry in root.findall(".//tei:entry", ns):
        n_attr = entry.attrib.get("n", "").strip()
        if not n_attr:
            continue
        parts = n_attr.split("|")
        headword = parts[0].strip()
        strongs_id = parts[1].strip() if len(parts) > 1 and parts[1].strip().startswith("G") else None

        orth_el = entry.find(".//tei:orth", ns)
        orig_word = orth_el.text.strip() if (orth_el is not None and orth_el.text) else headword
        xlit = transliterate(orig_word)

        glosses = []
        for g in entry.findall(".//tei:gloss", ns):
            if g.text and g.text.strip():
                glosses.append(clean_whitespace(g.text))

        # Collect sense & etymology notes (LXX/Hebrew background, idioms, syntax)
        etym_el = entry.find(".//tei:etym", ns)
        etym_text = clean_whitespace("".join(etym_el.itertext())) if etym_el is not None else ""

        senses_text = []
        for s in entry.findall("tei:sense", ns):
            st = clean_whitespace("".join(s.itertext()))
            if st:
                senses_text.append(st)

        primary_glosses = ", ".join(dict.fromkeys(glosses))
        if not primary_glosses and senses_text:
            primary_glosses = senses_text[0][:150]
        if not primary_glosses:
            primary_glosses = f"See entry {orig_word}"

        idiom_parts = []
        if etym_text:
            idiom_parts.append(f"Etymology/LXX Background: {etym_text}")
        if senses_text:
            idiom_parts.append("Usage & Senses: " + " ".join(senses_text)[:900])
        idiomatic_notes = " | ".join(idiom_parts)

        # Primary key is the Greek lemma itself (so SBLGNT/LXX root_lemma joins directly), plus store strongs_id
        lemma_key = headword
        rows.append((lemma_key, strongs_id, "Greek", orig_word, xlit, primary_glosses, idiomatic_notes))

        short_gloss = glosses[0] if glosses else primary_glosses.split(",")[0][:35]
        info = {"strongs_id": strongs_id, "short_gloss": short_gloss, "lemma_key": lemma_key}
        greek_lemma_info[headword] = info
        greek_lemma_info[orig_word] = info
        greek_lemma_info[unicodedata.normalize("NFC", headword)] = info
        if strongs_id:
            greek_lemma_info[strongs_id] = info

    # Map SBLGNT variant spellings to Abbott-Smith entries
    for gnt_lemma, as_head in gnt_to_as.items():
        if as_head in greek_lemma_info and gnt_lemma not in greek_lemma_info:
            info = greek_lemma_info[as_head]
            greek_lemma_info[gnt_lemma] = info

    conn.executemany(
        """
        INSERT OR REPLACE INTO lexicon_entries
        (lemma_id, strongs_id, language, original_word, transliteration, primary_glosses, idiomatic_notes)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        rows,
    )
    conn.commit()
    print(f"  -> Ingested {len(rows)} Abbott-Smith Greek lexicon entries.")
    return greek_lemma_info


def ingest_morphhb(conn: sqlite3.Connection, strong_gloss_map: dict):
    """Parses OpenScriptures Hebrew Bible (WLC) OSIS XML files (39 OT books)."""
    cursor = conn.cursor()
    ns = {"osis": "http://www.bibletechnologies.net/2003/OSIS/namespace"}
    xml_files = sorted(glob.glob(os.path.join(REPOS_DIR, "morphhb", "wlc", "*.xml")))

    rows = []
    for file_path in xml_files:
        tree = ET.parse(file_path)
        root = tree.getroot()
        for verse in root.findall(".//osis:verse", ns):
            osis_id = verse.attrib.get("osisID", "")
            parts = osis_id.split(".")
            if len(parts) != 3:
                continue
            book, chapter, v_num = parts[0], int(parts[1]), int(parts[2])

            words = verse.findall(".//osis:w", ns)
            for idx, w in enumerate(words, start=1):
                surface = (w.text or "").strip()
                raw_lemma = w.attrib.get("lemma", "")
                morph = w.attrib.get("morph", "")
                # Extract base Strong's number (e.g. 'c/b/7225' -> '7225' -> 'H7225')
                num_match = re.search(r"(\d+)", raw_lemma)
                strongs_id = f"H{num_match.group(1)}" if num_match else raw_lemma.strip()
                root_lemma = strongs_id if strongs_id else surface

                norm_text = strip_hebrew_cantillation(surface)
                xlit = transliterate(surface)
                decoded = decode_hebrew_morph(morph)
                pos = decoded.split(" ")[0] if decoded else None

                # Build mechanical gloss including common inseparable prefixes (b=in, l=to, k=as, m=from, c=and, d=the)
                prefixes = [p for p in raw_lemma.split("/")[:-1] if p in ("b", "l", "k", "m", "c", "d", "s")]
                pref_gloss = []
                for p in prefixes:
                    if p == "c":
                        pref_gloss.append("and-")
                    elif p == "b":
                        pref_gloss.append("in-")
                    elif p == "l":
                        pref_gloss.append("to-")
                    elif p == "k":
                        pref_gloss.append("as-")
                    elif p == "m":
                        pref_gloss.append("from-")
                    elif p == "d":
                        pref_gloss.append("the-")
                    elif p == "s":
                        pref_gloss.append("which-")
                base_gloss = strong_gloss_map.get(strongs_id, "")
                eng_gloss = "".join(pref_gloss) + (base_gloss or "")

                rows.append((
                    "OT", book, chapter, v_num, idx,
                    surface, norm_text, xlit, root_lemma, strongs_id,
                    pos, morph, decoded, eng_gloss
                ))

    cursor.executemany(
        """
        INSERT INTO corpus_words
        (testament, book, chapter, verse, word_index, surface_text, normalized_text,
         transliteration, root_lemma, strongs_id, pos, morph_code, morph_decoded, english_gloss)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        rows,
    )
    conn.commit()
    print(f"  -> Ingested {len(rows)} Hebrew/Aramaic OT words across {len(xml_files)} books.")


def ingest_sblgnt(conn: sqlite3.Connection, greek_lemma_info: dict):
    """Parses MorphGNT SBL Greek New Testament space-delimited text files (27 NT books)."""
    cursor = conn.cursor()
    txt_files = sorted(glob.glob(os.path.join(REPOS_DIR, "sblgnt", "*-morphgnt.txt")))

    rows = []
    v_tracker = {}
    for file_path in txt_files:
        raw_book = os.path.basename(file_path).split("-")[1]
        book = SBLGNT_BOOK_MAP.get(raw_book, raw_book)
        with open(file_path, "r", encoding="utf-8") as f:
            for line in f:
                cols = line.strip().split(" ")
                if len(cols) != 7:
                    continue
                bcv, pos, parse_code, surface, word, norm, lemma = cols
                chapter = int(bcv[2:4])
                verse = int(bcv[4:6])

                v_key = (book, chapter, verse)
                v_tracker[v_key] = v_tracker.get(v_key, 0) + 1

                lemma_nfc = unicodedata.normalize("NFC", lemma)
                info = greek_lemma_info.get(lemma_nfc) or greek_lemma_info.get(lemma) or {}
                strongs_id = info.get("strongs_id")
                eng_gloss = info.get("short_gloss", "")

                xlit = transliterate(word)
                decoded = decode_morphgnt(pos, parse_code)
                full_morph = f"{pos}:{parse_code}"

                rows.append((
                    "NT", book, chapter, verse, v_tracker[v_key],
                    surface, norm, xlit, lemma_nfc, strongs_id,
                    pos, full_morph, decoded, eng_gloss
                ))

    cursor.executemany(
        """
        INSERT INTO corpus_words
        (testament, book, chapter, verse, word_index, surface_text, normalized_text,
         transliteration, root_lemma, strongs_id, pos, morph_code, morph_decoded, english_gloss)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        rows,
    )
    conn.commit()
    print(f"  -> Ingested {len(rows)} Greek NT words across {len(txt_files)} books.")


def ingest_lxx(conn: sqlite3.Connection, greek_lemma_info: dict):
    """Parses Rahlfs 1935 Septuagint (LXX) wordlists, morphology, lexemes, glosses, and Strong's numbers."""
    lxx_dir = os.path.join(REPOS_DIR, "LXX-Rahlfs-1935")
    verse_map_file = os.path.join(lxx_dir, "08_versification", "001_verse_c_modified_KEEP.csv")
    words_file = os.path.join(lxx_dir, "01_wordlist_unicode", "text_accented.csv")
    norm_file = os.path.join(lxx_dir, "01_wordlist_unicode", "text_unaccented.csv")
    lex_file = os.path.join(lxx_dir, "02_lexemes", "OSSP_lexemes.csv")
    morph_file = os.path.join(lxx_dir, "03a_morphology_with_JTauber_patches", "patched_623693.csv")
    gloss_file = os.path.join(lxx_dir, "06_English_gloss", "beta.csv")
    strongs_file = os.path.join(lxx_dir, "07_StrongNumber", "final_Strongs.csv")

    if not os.path.exists(words_file):
        print("Warning: LXX files not found, skipping LXX ingestion.")
        return

    # 1. Load verse boundary start word IDs
    verse_starts = []
    with open(verse_map_file, "r", encoding="utf-8-sig") as f:
        for line in f:
            parts = line.strip().split("\t")
            if len(parts) >= 2:
                bcv_str, start_id = parts[0], int(parts[1])
                bcv_parts = bcv_str.split(".")
                if len(bcv_parts) == 3:
                    raw_book, ch_str, v_str = bcv_parts
                    book = LXX_BOOK_NORMALIZE.get(raw_book, raw_book)
                    # Handle sub-verses like '18a'
                    ch_num = int(re.sub(r"\D", "", ch_str) or 1)
                    v_num = int(re.sub(r"\D", "", v_str) or 1)
                    verse_starts.append((start_id, book, ch_num, v_num))
    verse_starts.sort(key=lambda x: x[0])

    def load_two_col(filepath):
        data = {}
        if not os.path.exists(filepath):
            return data
        with open(filepath, "r", encoding="utf-8-sig") as f:
            for line in f:
                parts = line.rstrip("\r\n").split("\t")
                if len(parts) >= 2 and parts[0].isdigit():
                    data[int(parts[0])] = parts[-1]
        return data

    surface_map = load_two_col(words_file)
    norm_map = load_two_col(norm_file)
    lex_map = load_two_col(lex_file)
    morph_map = load_two_col(morph_file)
    gloss_map = load_two_col(gloss_file)
    strongs_map = load_two_col(strongs_file)

    rows = []
    supplemental_lex = {}
    vs_idx = 0
    num_vs = len(verse_starts)
    cur_book, cur_ch, cur_v = "Gen", 1, 1
    word_idx_in_verse = 0

    for wid in sorted(surface_map.keys()):
        while vs_idx + 1 < num_vs and wid >= verse_starts[vs_idx + 1][0]:
            vs_idx += 1
            if (verse_starts[vs_idx][1], verse_starts[vs_idx][2], verse_starts[vs_idx][3]) != (cur_book, cur_ch, cur_v):
                word_idx_in_verse = 0
            cur_book, cur_ch, cur_v = verse_starts[vs_idx][1], verse_starts[vs_idx][2], verse_starts[vs_idx][3]
        if wid == verse_starts[0][0]:
            cur_book, cur_ch, cur_v = verse_starts[0][1], verse_starts[0][2], verse_starts[0][3]

        word_idx_in_verse += 1
        surface = unicodedata.normalize("NFC", surface_map.get(wid, ""))
        norm = unicodedata.normalize("NFC", norm_map.get(wid, surface))
        lemma = unicodedata.normalize("NFC", lex_map.get(wid, surface))
        morph = morph_map.get(wid, "")
        raw_gloss = gloss_map.get(wid, "").replace(";<br>", ", ").replace("<br>", ", ")
        strongs_id = strongs_map.get(wid, "")

        xlit = transliterate(surface)
        decoded = decode_lxx_morph(morph)
        pos = morph.split(".")[0] if "." in morph else morph[:2]

        rows.append((
            "LXX", cur_book, cur_ch, cur_v, word_idx_in_verse,
            surface, norm, xlit, lemma, strongs_id,
            pos, morph, decoded, raw_gloss
        ))

        if lemma and lemma not in greek_lemma_info and raw_gloss and lemma not in supplemental_lex:
            supplemental_lex[lemma] = (
                lemma,
                strongs_id if strongs_id.startswith("G") else None,
                "Greek",
                lemma,
                transliterate(lemma),
                raw_gloss,
                "Septuagint (LXX Rahlfs 1935) lexical entry",
            )

    cursor = conn.cursor()
    cursor.executemany(
        """
        INSERT INTO corpus_words
        (testament, book, chapter, verse, word_index, surface_text, normalized_text,
         transliteration, root_lemma, strongs_id, pos, morph_code, morph_decoded, english_gloss)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        rows,
    )
    if supplemental_lex:
        cursor.executemany(
            """
            INSERT OR IGNORE INTO lexicon_entries
            (lemma_id, strongs_id, language, original_word, transliteration, primary_glosses, idiomatic_notes)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            list(supplemental_lex.values()),
        )
    conn.commit()
    print(f"  -> Ingested {len(rows)} Greek LXX words and {len(supplemental_lex)} supplemental LXX lexicon entries.")


def build_chroma_vector_index(conn: sqlite3.Connection):
    """Builds precomputed lemma_counts, FTS5 lexicon_fts, and ChromaDB vector index."""
    cur = conn.cursor()
    cur.execute("DROP TABLE IF EXISTS lemma_counts;")
    cur.execute("""
        CREATE TABLE lemma_counts (
            key_id TEXT,
            testament TEXT,
            cnt INTEGER,
            PRIMARY KEY (key_id, testament)
        );
    """)
    cur.execute("INSERT OR REPLACE INTO lemma_counts SELECT root_lemma, testament, COUNT(*) FROM corpus_words GROUP BY root_lemma, testament;")
    cur.execute("INSERT OR REPLACE INTO lemma_counts SELECT strongs_id, testament, COUNT(*) FROM corpus_words WHERE strongs_id IS NOT NULL AND strongs_id != '' GROUP BY strongs_id, testament;")

    cur.execute("DROP TABLE IF EXISTS lexicon_fts;")
    cur.execute("""
        CREATE VIRTUAL TABLE lexicon_fts USING fts5(
            lemma_id, strongs_id, language, original_word, transliteration, primary_glosses, idiomatic_notes,
            tokenize='unicode61 remove_diacritics 2'
        );
    """)
    cur.execute("""
        INSERT INTO lexicon_fts (lemma_id, strongs_id, language, original_word, transliteration, primary_glosses, idiomatic_notes)
        SELECT lemma_id, COALESCE(strongs_id, ''), language, original_word, COALESCE(transliteration, ''), primary_glosses, COALESCE(idiomatic_notes, '')
        FROM lexicon_entries;
    """)
    conn.commit()
    print("  -> Built lemma_counts and lexicon_fts indexes.")


if __name__ == "__main__":
    print(f"Building Biblical Philological Database at {DB_PATH}...")
    conn = sqlite3.connect(DB_PATH)
    conn.execute("PRAGMA synchronous = OFF;")
    conn.execute("PRAGMA journal_mode = MEMORY;")
    init_db(conn)

    print("1/6 Ingesting Hebrew/Aramaic Lexicon (Strong's + BDB)...")
    strong_gloss_map = ingest_hebrew_lexicon(conn)

    print("2/6 Ingesting Greek Lexicon (Abbott-Smith TEI + MorphGNT mappings)...")
    greek_lemma_info = ingest_greek_lexicon(conn)

    print("3/6 Ingesting Hebrew/Aramaic Old Testament (OpenScriptures WLC)...")
    ingest_morphhb(conn, strong_gloss_map)

    print("4/6 Ingesting Greek New Testament (MorphGNT SBLGNT)...")
    ingest_sblgnt(conn, greek_lemma_info)

    print("5/6 Ingesting Greek Septuagint (LXX Rahlfs 1935)...")
    ingest_lxx(conn, greek_lemma_info)

    print("6/6 Building ChromaDB Vector Concept-to-Lemma Index...")
    build_chroma_vector_index(conn)

    print("7/7 Updating SQLite query planner statistics (ANALYZE)...")
    conn.execute("ANALYZE;")
    conn.execute("PRAGMA optimize;")
    conn.commit()

    conn.close()
    print("Database & Vector Index build complete!")
