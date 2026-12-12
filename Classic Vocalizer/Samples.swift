import Foundation

/// A sentence in each language, for previewing a voice. These are the same sentences the
/// differential tests use (Tools/reference/samples.py).
enum Samples {
    static func text(for language: String) -> String {
        if let exact = byLanguage[language] { return exact }
        // Fall back on the language without its region, then on English.
        let base = language.split(separator: "-").first.map(String.init) ?? language
        if let match = byLanguage.first(where: { $0.key.hasPrefix(base) })?.value { return match }
        return byLanguage["en-US"] ?? "Hello."
    }

    private static let byLanguage: [String: String] = [
        "ar-SA": "مرحبا، كيف حالك؟ اليوم يوم جميل.",
        "cs-CZ": "Dobrý den, jak se máte? Dnes je krásný den.",
        "da-DK": "Goddag, hvordan har du det? I dag er en smuk dag.",
        "de-DE": "Guten Tag, wie geht es Ihnen? Heute ist ein schöner Tag.",
        "el-GR": "Καλημέρα, τι κάνετε; Σήμερα είναι μια όμορφη μέρα.",
        "en-AU": "Hello, how are you going? It is a beautiful day, 42 degrees.",
        "en-GB": "Good afternoon. The time is 3:45 PM on the 21st of September.",
        "en-IE": "Good morning. The weather in Dublin is lovely today.",
        "en-ZA": "Good morning. The weather in Cape Town is lovely today.",
        "en-US": "Hello! This is Samantha. VoiceOver on, 12 new messages from Dr. Smith.",
        "es-ES": "Buenos días, ¿cómo está usted? Hoy hace un día precioso.",
        "es-MX": "Hola, ¿cómo estás? Hoy es un día muy bonito.",
        "fi-FI": "Hyvää päivää, mitä kuuluu? Tänään on kaunis päivä.",
        "fr-CA": "Bonjour, comment allez-vous? Il fait beau aujourd'hui.",
        "fr-FR": "Bonjour, comment allez-vous ? Il fait très beau aujourd'hui.",
        "hi-IN": "नमस्ते, आप कैसे हैं? आज का दिन बहुत सुंदर है।",
        "hu-HU": "Jó napot, hogy van? Ma szép nap van.",
        "id-ID": "Selamat siang, apa kabar? Hari ini cuacanya indah.",
        "it-IT": "Buongiorno, come sta? Oggi è una bella giornata.",
        "ja-JP": "こんにちは、お元気ですか？今日はいい天気ですね。",
        "ko-KR": "안녕하세요, 어떻게 지내세요? 오늘은 날씨가 좋네요.",
        "nl-BE": "Goedendag, hoe gaat het met u? Het is een mooie dag.",
        "nl-NL": "Goedemiddag, hoe gaat het? Vandaag is het mooi weer.",
        "no-NO": "God dag, hvordan har du det? I dag er det fint vær.",
        "nb-NO": "God dag, hvordan har du det? I dag er det fint vær.",
        "pl-PL": "Dzień dobry, jak się masz? Dzisiaj jest piękny dzień.",
        "pt-BR": "Bom dia, como vai você? Hoje está um dia lindo.",
        "pt-PT": "Bom dia, como está? Hoje está um dia bonito.",
        "ro-RO": "Bună ziua, ce mai faceți? Astăzi este o zi frumoasă.",
        "ru-RU": "Здравствуйте, как дела? Сегодня прекрасный день.",
        "sk-SK": "Dobrý deň, ako sa máte? Dnes je krásny deň.",
        "sv-SE": "God dag, hur mår du? Idag är det en vacker dag.",
        "th-TH": "สวัสดีครับ สบายดีไหม วันนี้อากาศดีมาก",
        "tr-TR": "Merhaba, nasılsınız? Bugün çok güzel bir gün.",
        "zh-CN": "你好，今天天气很好。我们去公园散步吧。",
        "zh-HK": "你好，今日天氣好好。我哋去公園散步啦。",
        "yue-HK": "你好，今日天氣好好。我哋去公園散步啦。",
        "zh-TW": "你好，今天天氣很好。我們去公園散步吧。",
    ]

    /// How a voice introduces itself, in its own language: "Hello! My name is Samantha." Each
    /// release has one voice per language, so the name is what tells them apart, and this is
    /// what tapping a voice speaks when nothing has been typed.
    static func greeting(for language: String, name: String) -> String {
        template(for: language).replacingOccurrences(of: "%@", with: name)
    }

    private static func template(for language: String) -> String {
        if let exact = greetings[language] { return exact }
        let base = language.split(separator: "-").first.map(String.init) ?? language
        if let match = greetings.first(where: { $0.key.hasPrefix(base) })?.value { return match }
        return greetings["en-US"] ?? "Hello! My name is %@."
    }

    private static let greetings: [String: String] = [
        "ar-SA": "مرحباً! اسمي %@.",
        "cs-CZ": "Dobrý den! Jmenuji se %@.",
        "da-DK": "Hej! Jeg hedder %@.",
        "de-DE": "Hallo! Ich heiße %@.",
        "el-GR": "Γεια σας! Με λένε %@.",
        "en-AU": "Hello! My name is %@.",
        "en-GB": "Hello! My name is %@.",
        "en-IE": "Hello! My name is %@.",
        "en-US": "Hello! My name is %@.",
        "en-ZA": "Hello! My name is %@.",
        "es-ES": "¡Hola! Me llamo %@.",
        "es-MX": "¡Hola! Me llamo %@.",
        "fi-FI": "Hei! Nimeni on %@.",
        "fr-CA": "Bonjour! Je m'appelle %@.",
        "fr-FR": "Bonjour ! Je m'appelle %@.",
        "hi-IN": "नमस्ते! मेरा नाम %@ है।",
        "hu-HU": "Üdvözlöm! A nevem %@.",
        "id-ID": "Halo! Nama saya %@.",
        "it-IT": "Ciao! Mi chiamo %@.",
        "ja-JP": "こんにちは！私の名前は%@です。",
        "ko-KR": "안녕하세요! 제 이름은 %@입니다.",
        "nb-NO": "Hei! Jeg heter %@.",
        "nl-BE": "Hallo! Mijn naam is %@.",
        "nl-NL": "Hallo! Mijn naam is %@.",
        "no-NO": "Hei! Jeg heter %@.",
        "pl-PL": "Cześć! Nazywam się %@.",
        "pt-BR": "Olá! Meu nome é %@.",
        "pt-PT": "Olá! O meu nome é %@.",
        "ro-RO": "Bună! Numele meu este %@.",
        "ru-RU": "Здравствуйте! Меня зовут %@.",
        "sk-SK": "Dobrý deň! Volám sa %@.",
        "sv-SE": "Hej! Jag heter %@.",
        "th-TH": "สวัสดีค่ะ! ฉันชื่อ%@",
        "tr-TR": "Merhaba! Benim adım %@.",
        "yue-HK": "你好！我叫%@。",
        "zh-CN": "你好！我叫%@。",
        "zh-HK": "你好！我叫%@。",
        "zh-TW": "你好！我叫%@。",
    ]
}
