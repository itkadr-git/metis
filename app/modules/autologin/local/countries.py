"""Country table (ITU E.164 calling codes) and phone-number parsing for the sign-in. Built in, no dependencies.

(ISO, English name, Russian name, calling code). Shared codes: the FIRST row of a code is the default
(+1 -> United States, +7 -> Russia; +7 numbers whose national part starts with 6 or 7
are Kazakhstan, which Russia never uses).
An explicit country (the owner's choice in the UI) always overrides the guess.
"""

import re

COUNTRIES = [
    ("US", "United States", "Соединённые Штаты", "1"),
    ("CA", "Canada", "Канада", "1"),
    ("RU", "Russia", "Россия", "7"),
    ("KZ", "Kazakhstan", "Казахстан", "7"),
    ("EG", "Egypt", "Египет", "20"),
    ("ZA", "South Africa", "ЮАР", "27"),
    ("GR", "Greece", "Греция", "30"),
    ("NL", "Netherlands", "Нидерланды", "31"),
    ("BE", "Belgium", "Бельгия", "32"),
    ("FR", "France", "Франция", "33"),
    ("ES", "Spain", "Испания", "34"),
    ("HU", "Hungary", "Венгрия", "36"),
    ("IT", "Italy", "Италия", "39"),
    ("RO", "Romania", "Румыния", "40"),
    ("CH", "Switzerland", "Швейцария", "41"),
    ("AT", "Austria", "Австрия", "43"),
    ("GB", "United Kingdom", "Великобритания", "44"),
    ("DK", "Denmark", "Дания", "45"),
    ("SE", "Sweden", "Швеция", "46"),
    ("NO", "Norway", "Норвегия", "47"),
    ("PL", "Poland", "Польша", "48"),
    ("DE", "Germany", "Германия", "49"),
    ("PE", "Peru", "Перу", "51"),
    ("MX", "Mexico", "Мексика", "52"),
    ("CU", "Cuba", "Куба", "53"),
    ("AR", "Argentina", "Аргентина", "54"),
    ("BR", "Brazil", "Бразилия", "55"),
    ("CL", "Chile", "Чили", "56"),
    ("CO", "Colombia", "Колумбия", "57"),
    ("VE", "Venezuela", "Венесуэла", "58"),
    ("MY", "Malaysia", "Малайзия", "60"),
    ("AU", "Australia", "Австралия", "61"),
    ("ID", "Indonesia", "Индонезия", "62"),
    ("PH", "Philippines", "Филиппины", "63"),
    ("NZ", "New Zealand", "Новая Зеландия", "64"),
    ("SG", "Singapore", "Сингапур", "65"),
    ("TH", "Thailand", "Таиланд", "66"),
    ("JP", "Japan", "Япония", "81"),
    ("KR", "South Korea", "Южная Корея", "82"),
    ("VN", "Vietnam", "Вьетнам", "84"),
    ("CN", "China", "Китай", "86"),
    ("TR", "Turkey", "Турция", "90"),
    ("IN", "India", "Индия", "91"),
    ("PK", "Pakistan", "Пакистан", "92"),
    ("AF", "Afghanistan", "Афганистан", "93"),
    ("LK", "Sri Lanka", "Шри-Ланка", "94"),
    ("MM", "Myanmar", "Мьянма", "95"),
    ("IR", "Iran", "Иран", "98"),
    ("SS", "South Sudan", "Южный Судан", "211"),
    ("MA", "Morocco", "Марокко", "212"),
    ("DZ", "Algeria", "Алжир", "213"),
    ("TN", "Tunisia", "Тунис", "216"),
    ("LY", "Libya", "Ливия", "218"),
    ("GM", "Gambia", "Гамбия", "220"),
    ("SN", "Senegal", "Сенегал", "221"),
    ("MR", "Mauritania", "Мавритания", "222"),
    ("ML", "Mali", "Мали", "223"),
    ("GN", "Guinea", "Гвинея", "224"),
    ("CI", "Côte d'Ivoire", "Кот-д’Ивуар", "225"),
    ("BF", "Burkina Faso", "Буркина-Фасо", "226"),
    ("NE", "Niger", "Нигер", "227"),
    ("TG", "Togo", "Того", "228"),
    ("BJ", "Benin", "Бенин", "229"),
    ("MU", "Mauritius", "Маврикий", "230"),
    ("LR", "Liberia", "Либерия", "231"),
    ("SL", "Sierra Leone", "Сьерра-Леоне", "232"),
    ("GH", "Ghana", "Гана", "233"),
    ("NG", "Nigeria", "Нигерия", "234"),
    ("TD", "Chad", "Чад", "235"),
    ("CF", "Central African Republic", "ЦАР", "236"),
    ("CM", "Cameroon", "Камерун", "237"),
    ("CV", "Cape Verde", "Кабо-Верде", "238"),
    ("ST", "São Tomé and Príncipe", "Сан-Томе и Принсипи", "239"),
    ("GQ", "Equatorial Guinea", "Экваториальная Гвинея", "240"),
    ("GA", "Gabon", "Габон", "241"),
    ("CG", "Congo", "Республика Конго", "242"),
    ("CD", "DR Congo", "ДР Конго", "243"),
    ("AO", "Angola", "Ангола", "244"),
    ("GW", "Guinea-Bissau", "Гвинея-Бисау", "245"),
    ("SC", "Seychelles", "Сейшелы", "248"),
    ("SD", "Sudan", "Судан", "249"),
    ("RW", "Rwanda", "Руанда", "250"),
    ("ET", "Ethiopia", "Эфиопия", "251"),
    ("SO", "Somalia", "Сомали", "252"),
    ("DJ", "Djibouti", "Джибути", "253"),
    ("KE", "Kenya", "Кения", "254"),
    ("TZ", "Tanzania", "Танзания", "255"),
    ("UG", "Uganda", "Уганда", "256"),
    ("BI", "Burundi", "Бурунди", "257"),
    ("MZ", "Mozambique", "Мозамбик", "258"),
    ("ZM", "Zambia", "Замбия", "260"),
    ("MG", "Madagascar", "Мадагаскар", "261"),
    ("RE", "Réunion", "Реюньон", "262"),
    ("ZW", "Zimbabwe", "Зимбабве", "263"),
    ("NA", "Namibia", "Намибия", "264"),
    ("MW", "Malawi", "Малави", "265"),
    ("LS", "Lesotho", "Лесото", "266"),
    ("BW", "Botswana", "Ботсвана", "267"),
    ("SZ", "Eswatini", "Эсватини", "268"),
    ("KM", "Comoros", "Коморы", "269"),
    ("ER", "Eritrea", "Эритрея", "291"),
    ("AW", "Aruba", "Аруба", "297"),
    ("FO", "Faroe Islands", "Фарерские острова", "298"),
    ("GL", "Greenland", "Гренландия", "299"),
    ("GI", "Gibraltar", "Гибралтар", "350"),
    ("PT", "Portugal", "Португалия", "351"),
    ("LU", "Luxembourg", "Люксембург", "352"),
    ("IE", "Ireland", "Ирландия", "353"),
    ("IS", "Iceland", "Исландия", "354"),
    ("AL", "Albania", "Албания", "355"),
    ("MT", "Malta", "Мальта", "356"),
    ("CY", "Cyprus", "Кипр", "357"),
    ("FI", "Finland", "Финляндия", "358"),
    ("BG", "Bulgaria", "Болгария", "359"),
    ("LT", "Lithuania", "Литва", "370"),
    ("LV", "Latvia", "Латвия", "371"),
    ("EE", "Estonia", "Эстония", "372"),
    ("MD", "Moldova", "Молдова", "373"),
    ("AM", "Armenia", "Армения", "374"),
    ("BY", "Belarus", "Беларусь", "375"),
    ("AD", "Andorra", "Андорра", "376"),
    ("MC", "Monaco", "Монако", "377"),
    ("SM", "San Marino", "Сан-Марино", "378"),
    ("UA", "Ukraine", "Украина", "380"),
    ("RS", "Serbia", "Сербия", "381"),
    ("ME", "Montenegro", "Черногория", "382"),
    ("XK", "Kosovo", "Косово", "383"),
    ("HR", "Croatia", "Хорватия", "385"),
    ("SI", "Slovenia", "Словения", "386"),
    ("BA", "Bosnia and Herzegovina", "Босния и Герцеговина", "387"),
    ("MK", "North Macedonia", "Северная Македония", "389"),
    ("CZ", "Czechia", "Чехия", "420"),
    ("SK", "Slovakia", "Словакия", "421"),
    ("LI", "Liechtenstein", "Лихтенштейн", "423"),
    ("BZ", "Belize", "Белиз", "501"),
    ("GT", "Guatemala", "Гватемала", "502"),
    ("SV", "El Salvador", "Сальвадор", "503"),
    ("HN", "Honduras", "Гондурас", "504"),
    ("NI", "Nicaragua", "Никарагуа", "505"),
    ("CR", "Costa Rica", "Коста-Рика", "506"),
    ("PA", "Panama", "Панама", "507"),
    ("HT", "Haiti", "Гаити", "509"),
    ("BO", "Bolivia", "Боливия", "591"),
    ("GY", "Guyana", "Гайана", "592"),
    ("EC", "Ecuador", "Эквадор", "593"),
    ("PY", "Paraguay", "Парагвай", "595"),
    ("SR", "Suriname", "Суринам", "597"),
    ("UY", "Uruguay", "Уругвай", "598"),
    ("BN", "Brunei", "Бруней", "673"),
    ("PG", "Papua New Guinea", "Папуа — Новая Гвинея", "675"),
    ("FJ", "Fiji", "Фиджи", "679"),
    ("KP", "North Korea", "КНДР", "850"),
    ("HK", "Hong Kong", "Гонконг", "852"),
    ("MO", "Macao", "Макао", "853"),
    ("KH", "Cambodia", "Камбоджа", "855"),
    ("LA", "Laos", "Лаос", "856"),
    ("BD", "Bangladesh", "Бангладеш", "880"),
    ("TW", "Taiwan", "Тайвань", "886"),
    ("MV", "Maldives", "Мальдивы", "960"),
    ("LB", "Lebanon", "Ливан", "961"),
    ("JO", "Jordan", "Иордания", "962"),
    ("SY", "Syria", "Сирия", "963"),
    ("IQ", "Iraq", "Ирак", "964"),
    ("KW", "Kuwait", "Кувейт", "965"),
    ("SA", "Saudi Arabia", "Саудовская Аравия", "966"),
    ("YE", "Yemen", "Йемен", "967"),
    ("OM", "Oman", "Оман", "968"),
    ("PS", "Palestine", "Палестина", "970"),
    ("AE", "United Arab Emirates", "ОАЭ", "971"),
    ("IL", "Israel", "Израиль", "972"),
    ("BH", "Bahrain", "Бахрейн", "973"),
    ("QA", "Qatar", "Катар", "974"),
    ("BT", "Bhutan", "Бутан", "975"),
    ("MN", "Mongolia", "Монголия", "976"),
    ("NP", "Nepal", "Непал", "977"),
    ("TJ", "Tajikistan", "Таджикистан", "992"),
    ("TM", "Turkmenistan", "Туркменистан", "993"),
    ("AZ", "Azerbaijan", "Азербайджан", "994"),
    ("GE", "Georgia", "Грузия", "995"),
    ("KG", "Kyrgyzstan", "Киргизия", "996"),
    ("UZ", "Uzbekistan", "Узбекистан", "998"),
]

BY_ISO = {c[0]: c for c in COUNTRIES}
_DIALS = {}
for _c in COUNTRIES:
    _DIALS.setdefault(_c[3], _c[0])


def view():
    """For the UI: [{iso, name, name_ru, dial}]."""
    return [{"iso": i, "name": en, "name_ru": ru, "dial": d} for i, en, ru, d in COUNTRIES]


def search(q, limit=12):
    """Filter by Russian / English name or by calling code ("+44", "44", "united", "герм")."""
    s = (q or "").strip().lower().lstrip("+")
    if not s:
        return view()[:limit]
    out = []
    for i, en, ru, d in COUNTRIES:
        if s.isdigit() and d.startswith(s) or s in en.lower() or s in ru.lower() or s == i.lower():
            out.append({"iso": i, "name": en, "name_ru": ru, "dial": d})
    out.sort(
        key=lambda c: (
            not (c["name"].lower().startswith(s) or c["name_ru"].lower().startswith(s) or c["dial"] == s),
            c["name_ru"],
        )
    )
    return out[:limit]


def parse_phone(raw, country=None):
    """Return phone fields or raise a Russian ValueError without the entered number.
    "+<code> <number>" with spaces / brackets / dashes; "00<code>" also accepted. `country` (ISO) overrides the guess:
    the number may then be national only, or international with that country's code."""
    s = str(raw or "").strip()
    if not re.fullmatch(r"\+?[0-9][0-9 ()\-.]{4,28}", s):
        raise ValueError("Номер указан неверно. Формат: +<код страны> <номер>, например +7 900 123-45-67")
    digits = re.sub(r"\D", "", s)
    intl = s.startswith("+") or digits.startswith("00")
    if digits.startswith("00") and not s.startswith("+"):
        digits = digits[2:]
    if country:
        c = BY_ISO.get(str(country).upper())
        if not c:
            raise ValueError("Неизвестная страна")
        dial = c[3]
        if intl:
            if not digits.startswith(dial):
                raise ValueError("Код номера не совпадает с выбранной страной")
            national = digits[len(dial) :]
        else:
            national = digits
        iso = c[0]
    else:
        if not intl:
            raise ValueError("Укажите номер с кодом страны (+7 …) или выберите страну")
        dial = next((digits[:k] for k in (3, 2, 1) if digits[:k] in _DIALS), None)
        if not dial:
            raise ValueError("Код страны не распознан")
        national = digits[len(dial) :]
        iso = _DIALS[dial]
        if dial == "7" and national[:1] in ("6", "7"):
            iso = "KZ"
    if not 4 <= len(national) <= 14 or len(dial) + len(national) > 15:
        raise ValueError("Длина номера неверна")
    c = BY_ISO[iso]
    return {
        "iso": iso,
        "dial": dial,
        "national": national,
        "e164": "+" + dial + national,
        "name": c[1],
        "name_ru": c[2],
    }
