from __future__ import annotations

from app.agents.language import LanguageCode

_SLOT_LABELS: dict[LanguageCode, dict[str, str]] = {
    "en": {"morning": "morning", "afternoon": "afternoon", "evening": "evening"},
    "hinglish": {"morning": "subah", "afternoon": "dopahar", "evening": "shaam"},
    "hi": {"morning": "सुबह", "afternoon": "दोपहर", "evening": "शाम"},
    "ta": {"morning": "காலை", "afternoon": "மதியம்", "evening": "மாலை"},
}


def slot_label(lang: LanguageCode, slot: str) -> str:
    return _SLOT_LABELS.get(lang, _SLOT_LABELS["en"]).get(slot, slot)


def opening_message(
    *,
    preferred_language: str | None,
    customer_first_name: str,
    brand: str,
    item_summary: str,
    cod_amount: str,
    reason_code: str,
    courier_remark: str | None,
) -> str:
    name = customer_first_name or "Customer"
    order_ref = f"{brand} order ({item_summary}, ₹{cod_amount} COD)"

    if preferred_language == "hi":
        base = f"नमस्ते {name}, आपका {order_ref} डिलीवर नहीं हो सका"
        if reason_code == "ADDRESS_ISSUE":
            return f"{base} (पते में समस्या: {courier_remark or 'अधूरा पता'})। कृपया मकान नंबर, लैंडमार्क और 6 अंकों का पिनकोड साझा करें।"
        if reason_code == "COD_NOT_READY":
            return f"{base} (नकद तैयार नहीं था)। क्या आप ऑनलाइन प्रीपेड लिंक से भुगतान करना चाहेंगे या नया डिलीवरी समय चुनना चाहेंगे?"
        if reason_code == "CUSTOMER_REFUSED":
            return f"{base}। कृपया बताएं क्या आप री-अटेम्प्ट चाहते हैं या ऑर्डर वापस (RTO) कराना चाहते हैं?"
        return f"{base}। कृपया डिलीवरी के लिए अपनी पसंदीदा तारीख (आज से अगले 3 दिनों में, रविवार छोड़कर) और समय (सुबह/दोपहर/शाम) बताएं।"

    if preferred_language == "ta":
        base = f"வணக்கம் {name}, உங்கள் {order_ref} டெலிவரி செய்ய முடியவில்லை"
        if reason_code == "ADDRESS_ISSUE":
            return f"{base} (முகவரி சிக்கல்). தயவுசெய்து வீட்டு எண், அடையாளம் (landmark) மற்றும் 6 இலக்க பின்கோடு வழங்கவும்."
        if reason_code == "COD_NOT_READY":
            return f"{base} (பணம் தயாராக இல்லை). ஆன்லைன் ப்ரீபெய்ட் இணைப்பு வேண்டுமா அல்லது மறு டெலிவரி நேரம் வேண்டுமா?"
        if reason_code == "CUSTOMER_REFUSED":
            return f"{base}. மறு டெலிவரி வேண்டுமா அல்லது ஆர்டரை ரத்து/திருப்பி அனுப்பலாமா?"
        return f"{base}. மறு டெலிவரிக்கு உங்கள் விருப்பமான தேதி (இன்று முதல் 3 நாட்கள், ஞாயிறு தவிர) மற்றும் நேரம் (காலை/மதியம்/மாலை) சொல்லுங்கள்."

    if preferred_language == "hinglish":
        base = f"Hi {name}, aapka {order_ref} deliver nahi ho paya"
        if reason_code == "ADDRESS_ISSUE":
            return f"{base} (address issue). Please house number, landmark aur 6-digit pincode share karein."
        if reason_code == "COD_NOT_READY":
            return f"{base} (cash ready nahi tha). Kya aap online prepaid pay karna chahenge ya naya slot schedule karein?"
        if reason_code == "CUSTOMER_REFUSED":
            return f"{base}. Please batayein kya aap reattempt chahte hain ya cancel/return karna chahte hain?"
        return f"{base}. Please next 3 din mein (Sunday chhodkar) delivery ki date aur slot (subah/dopahar/shaam) batayein."

    # Default 'en' or null (invites customer in preferred language)
    if reason_code == "ADDRESS_ISSUE":
        core = (
            f"Hi {name}, your {order_ref} could not be delivered due to an address issue"
            f" ({courier_remark or 'details incomplete'}). Please share your house/flat number, landmark, and 6-digit pincode."
        )
    elif reason_code == "COD_NOT_READY":
        core = (
            f"Hi {name}, your {order_ref} could not be delivered as cash was not ready. "
            "Would you like to switch to online prepaid payment or schedule a new delivery slot?"
        )
    elif reason_code == "CUSTOMER_REFUSED":
        core = (
            f"Hi {name}, our delivery partner noted your {order_ref} was refused. "
            "Would you like us to reattempt delivery or confirm cancellation/return?"
        )
    else:
        core = (
            f"Hi {name}, your {order_ref} could not be delivered ({courier_remark or reason_code}). "
            "Please share your preferred delivery date (within 3 days, excluding Sunday) and slot (morning, afternoon, or evening)."
        )

    if preferred_language is None:
        return f"{core} (Aap Hindi/Hinglish/Tamil mein bhi reply kar sakte hain.)"
    return core


def prompt_confirm_reattempt(lang: LanguageCode, date_iso: str, slot: str) -> str:
    sl = slot_label(lang, slot)
    if lang == "hi":
        return f"कृपया पुष्टि करें: क्या हम {date_iso} ({sl}) के लिए री-डिलीवरी शेड्यूल करें?"
    if lang == "hinglish":
        return f"Please confirm karein: kya hum aapki delivery {date_iso} ({sl}) ke liye schedule karein?"
    if lang == "ta":
        return f"தயவுசெய்து உறுதிப்படுத்தவும்: {date_iso} ({sl}) அன்று மறு டெலிவரி செய்யலாமா?"
    return f"Please confirm: should we schedule your delivery for {date_iso} ({sl})?"


def msg_reattempt_confirmed(lang: LanguageCode, date_iso: str, slot: str) -> str:
    sl = slot_label(lang, slot)
    if lang == "hi":
        return f"धन्यवाद! आपकी डिलीवरी {date_iso} ({sl}) के लिए शेड्यूल कर दी गई है।"
    if lang == "hinglish":
        return f"Shukriya! Aapki delivery {date_iso} ({sl}) ke liye schedule kar di gayi hai."
    if lang == "ta":
        return f"நன்றி! உங்கள் டெலிவரி {date_iso} ({sl}) அன்று திட்டமிடப்பட்டுள்ளது."
    return f"Thank you! Your delivery has been scheduled for {date_iso} ({sl})."


def prompt_invalid_date(lang: LanguageCode, *, sunday: bool, out_of_window: bool) -> str:
    if lang == "hi":
        return (
            "रविवार को डिलीवरी उपलब्ध नहीं है।" if sunday else "कृपया आज से अगले 3 दिनों के भीतर की तारीख चुनें (रविवार छोड़कर)।"
        ) + " कृपया वैध तारीख और समय (सुबह/दोपहर/शाम) बताएं।"
    if lang == "hinglish":
        return (
            "Sunday ko delivery available nahi hai." if sunday else "Please aaj se agle 3 din ke andar ki date chunein (Sunday chhodkar)."
        ) + " Valid date aur slot (subah/dopahar/shaam) batayein."
    if lang == "ta":
        return (
            "ஞாயிற்றுக்கிழமை டெலிவரி இல்லை." if sunday else "இன்று முதல் 3 நாட்களுக்குள் உள்ள தேதியைத் தேர்ந்தெடுக்கவும் (ஞாயிறு தவிர)."
        ) + " சரியான தேதி மற்றும் நேரத்தை (காலை/மதியம்/மாலை) சொல்லுங்கள்."
    reason = "Sundays are not available for delivery." if sunday else "Delivery can only be scheduled from today up to 3 days ahead (excluding Sunday)."
    return f"{reason} Please share a valid date and slot (morning, afternoon, or evening)."


def prompt_need_date_or_slot(lang: LanguageCode, *, need_date: bool, need_slot: bool) -> str:
    if lang == "hi":
        if need_date and need_slot:
            return "कृपया अपनी पसंदीदा तारीख (अगले 3 दिनों में, रविवार छोड़कर) और समय (सुबह/दोपहर/शाम) बताएं।"
        if need_date:
            return "कृपया बताएं कि आप किस तारीख (आज से 3 दिनों के भीतर, रविवार छोड़कर) को डिलीवरी चाहते हैं?"
        return "कृपया समय चुनें: सुबह, दोपहर या शाम?"
    if lang == "hinglish":
        if need_date and need_slot:
            return "Please agle 3 din mein (Sunday chhodkar) date aur slot (subah/dopahar/shaam) batayein."
        if need_date:
            return "Please batayein kis date ko delivery chahiye (aaj se 3 din mein, Sunday chhodkar)?"
        return "Please slot batayein: subah, dopahar ya shaam?"
    if lang == "ta":
        if need_date and need_slot:
            return "விரும்பிய தேதி (3 நாட்களுக்குள், ஞாயிறு தவிர) மற்றும் நேரம் (காலை/மதியம்/மாலை) சொல்லுங்கள்."
        if need_date:
            return "எந்த தேதியில் டெலிவரி வேண்டும் (இன்று முதல் 3 நாட்களுக்குள், ஞாயிறு தவிர)?"
        return "நேரத்தைத் தேர்ந்தெடுக்கவும்: காலை, மதியம் அல்லது மாலை?"
    if need_date and need_slot:
        return "Please share your preferred delivery date (today through 3 days ahead, excluding Sunday) and slot (morning, afternoon, or evening)."
    if need_date:
        return "Which delivery date works best (today through 3 days ahead, excluding Sunday)?"
    return "Which delivery slot works best: morning, afternoon, or evening?"


def prompt_bad_pincode(lang: LanguageCode, *, malformed: bool) -> str:
    if lang == "hi":
        if malformed:
            return "यह पिनकोड मान्य नहीं लग रहा है। कृपया सही 6 अंकों का पिनकोड भेजें।"
        return "क्षमा करें, यह पिनकोड वर्तमान में डिलीवरी के लिए उपलब्ध नहीं है। कृपया कोई अन्य सेवा योग्य 6 अंकों का पिनकोड साझा करें।"
    if lang == "hinglish":
        if malformed:
            return "Yeh pincode valid nahi lag raha. Please sahi 6-digit pincode share karein."
        return "Sorry, yeh pincode abhi serviceable nahi hai. Please koi doosra serviceable 6-digit pincode batayein."
    if lang == "ta":
        if malformed:
            return "இந்த பின்கோடு சரியாக இல்லை. தயவுசெய்து சரியான 6 இலக்க பின்கோடை அனுப்பவும்."
        return "மன்னிக்கவும், இந்த பின்கோடு பகுதிக்கு தற்போது சேவை இல்லை. தயவுசெய்து வேறு 6 இலக்க பின்கோடை வழங்கவும்."
    if malformed:
        return "That pincode format does not look valid. Please provide a valid 6-digit pincode."
    return "Sorry, that pincode is currently not serviceable. Please share an alternate serviceable 6-digit pincode."


def prompt_missing_address_parts(lang: LanguageCode, *, need_line1: bool, need_landmark: bool, need_pincode: bool) -> str:
    if lang == "hi":
        missing = []
        if need_line1:
            missing.append("मकान/फ्लैट नंबर सहित पूरा पता")
        if need_landmark:
            missing.append("नजदीकी लैंडमार्क")
        if need_pincode:
            missing.append("6 अंकों का पिनकोड")
        return f"पता अपडेट करने के लिए कृपया {', '.join(missing)} साझा करें।"
    if lang == "hinglish":
        missing = []
        if need_line1:
            missing.append("house/flat number ke saath poora address")
        if need_landmark:
            missing.append("landmark")
        if need_pincode:
            missing.append("6-digit pincode")
        return f"Address update karne ke liye please {', '.join(missing)} share karein."
    if lang == "ta":
        missing = []
        if need_line1:
            missing.append("வீட்டு எண்ணுடன் முழு முகவரி")
        if need_landmark:
            missing.append("அருகிலுள்ள அடையாளம் (landmark)")
        if need_pincode:
            missing.append("6 இலக்க பின்கோடு")
        return f"முகவரியை மாற்ற தயவுசெய்து {', '.join(missing)} வழங்கவும்."
    missing_en = []
    if need_line1:
        missing_en.append("complete address with house/flat number")
    if need_landmark:
        missing_en.append("a nearby landmark")
    if need_pincode:
        missing_en.append("a 6-digit pincode")
    return f"To update your delivery address, please provide {', '.join(missing_en)}."


def prompt_confirm_address(lang: LanguageCode) -> str:
    if lang == "hi":
        return "आपका पता और पिनकोड सत्यापित हो गया है। कृपया पुष्टि करें कि क्या हम इसे डिलीवरी के लिए अपडेट करें?"
    if lang == "hinglish":
        return "Aapka updated address aur serviceable pincode verify ho gaya hai. Please confirm karein, kya hum ise update karein?"
    if lang == "ta":
        return "உங்கள் முகவரி மற்றும் பின்கோடு சரிபார்க்கப்பட்டது. டெலிவரிக்காக இதை உறுதிப்படுத்தலாமா?"
    return "Your updated address details and serviceable pincode are verified. Please confirm if we should submit this address update."


def msg_address_confirmed(lang: LanguageCode) -> str:
    if lang == "hi":
        return "धन्यवाद! आपका नया डिलीवरी पता सिस्टम में अपडेट कर दिया गया है।"
    if lang == "hinglish":
        return "Shukriya! Aapka naya delivery address update kar diya gaya hai."
    if lang == "ta":
        return "நன்றி! உங்கள் புதிய டெலிவரி முகவரி புதுப்பிக்கப்பட்டது."
    return "Thank you! Your delivery address has been updated for the next attempt."


def prompt_confirm_prepaid(lang: LanguageCode, cod_amount: str) -> str:
    if lang == "hi":
        return f"कृपया पुष्टि करें: क्या हम आपके ₹{cod_amount} के ऑर्डर को ऑनलाइन प्रीपेड भुगतान पर स्विच करके पेमेंट लिंक जनरेट करें?"
    if lang == "hinglish":
        return f"Please confirm karein: kya hum aapke ₹{cod_amount} order ko online prepaid pe switch karke payment link generate karein?"
    if lang == "ta":
        return f"தயவுசெய்து உறுதிப்படுத்தவும்: உங்கள் ₹{cod_amount} ஆர்டரை ஆன்லைன் ப்ரீபெய்டாக மாற்றி பேமெண்ட் இணைப்பு அனுப்பலாமா?"
    return f"Please confirm: would you like us to switch your ₹{cod_amount} order to prepaid and generate your online payment link?"


def msg_prepaid_confirmed(lang: LanguageCode, payment_link: str | None) -> str:
    if payment_link:
        if lang == "hi":
            return f"ऑर्डर प्रीपेड मोड में बदल दिया गया है। कृपया इस लिंक से भुगतान पूरा करें: {payment_link} (भुगतान पूरा होने के बाद ही कन्फर्म माना जाएगा)।"
        if lang == "hinglish":
            return f"Order prepaid mode mein switch ho gaya hai. Please is link se payment complete karein: {payment_link} (payment complete hone par confirm hoga)."
        if lang == "ta":
            return f"உங்கள் ஆர்டர் ப்ரீபெய்டாக மாற்றப்பட்டது. இந்த இணைப்பில் பணம் செலுத்தவும்: {payment_link} (பணம் செலுத்திய பின் உறுதி செய்யப்படும்)."
        return f"Your order has been switched to prepaid mode. Please complete payment using this link: {payment_link} (settlement completes once paid)."
    if lang == "hi":
        return "आपका ऑर्डर प्रीपेड मोड में अपडेट कर दिया गया है। पेमेंट लिंक प्रक्रिया में है।"
    if lang == "hinglish":
        return "Aapka order prepaid mode mein switch kar diya gaya hai."
    if lang == "ta":
        return "உங்கள் ஆர்டர் ப்ரீபெய்ட் முறைக்கு மாற்றப்பட்டது."
    return "Your order has been switched to prepaid payment mode."


def prompt_confirm_rto(lang: LanguageCode, never_ordered: bool) -> str:
    if lang == "hi":
        note = "असुविधा के लिए खेद है।" if never_ordered else ""
        return f"{note} कृपया पुष्टि करें कि क्या हम यह ऑर्डर रद्द करके वापस (RTO) भेज दें?".strip()
    if lang == "hinglish":
        note = "Inconvenience ke liye sorry." if never_ordered else ""
        return f"{note} Please confirm karein, kya hum yeh order cancel / return (RTO) mark kar dein?".strip()
    if lang == "ta":
        note = "சிரமத்திற்கு வருந்துகிறோம்." if never_ordered else ""
        return f"{note} இந்த ஆர்டரை ரத்து செய்து திருப்பி அனுப்ப (RTO) உறுதிப்படுத்தலாமா?".strip()
    note = "We apologize for the confusion. " if never_ordered else ""
    return f"{note}Please confirm if you want us to cancel and return this shipment to the seller (RTO)."


def msg_rto_confirmed(lang: LanguageCode) -> str:
    if lang == "hi":
        return "पुष्टि के लिए धन्यवाद। आपका ऑर्डर रद्दीकरण और वापसी (RTO) के लिए चिह्नित कर दिया गया है।"
    if lang == "hinglish":
        return "Confirm karne ke liye shukriya. Aapka order return (RTO) mark kar diya gaya hai."
    if lang == "ta":
        return "உறுதிப்படுத்தியதற்கு நன்றி. உங்கள் ஆர்டர் திருப்பி அனுப்ப (RTO) பதிவு செய்யப்பட்டுள்ளது."
    return "Thank you for confirming. Your shipment has been marked for return to origin (RTO)."


def msg_opt_out_ack(lang: LanguageCode) -> str:
    if lang == "hi":
        return "आपका ऑप्ट-आउट अनुरोध दर्ज कर लिया गया है। अब आपको इस विषय में कोई और संदेश नहीं भेजा जाएगा।"
    if lang == "hinglish":
        return "Aapko opt-out kar diya gaya hai. Ab aapko is delivery ke liye aage koi message nahi aayega."
    if lang == "ta":
        return "உங்கள் விருப்பத்தின்படி செய்திகள் நிறுத்தப்பட்டுள்ளன. இனி எந்த செய்தியும் அனுப்பப்படாது."
    return "You have been opted out immediately. You will receive no further automated messages from us."


def msg_close_politely(lang: LanguageCode) -> str:
    if lang == "hi":
        return "असुविधा के लिए क्षमा करें। हम इस बातचीत को यहीं समाप्त कर रहे हैं; सहायता के लिए हमारी ऑपरेशंस टीम आपसे संपर्क कर सकती है।"
    if lang == "hinglish":
        return "Asamanjas ke liye sorry. Hum yeh chat yahin close kar rahe hain; zaroorat ho toh hamari operations team aapki madad karegi."
    if lang == "ta":
        return "சிரமத்திற்கு வருந்துகிறோம். இந்த உரையாடலை இத்துடன் முடிக்கிறோம்; உதவிக்கு எங்கள் குழுவைத் தொடர்பு கொள்ளலாம்."
    return "We apologize for any inconvenience. We are closing this automated chat now and passing this to our operations desk if you need support."


def msg_redirect(lang: LanguageCode, escalated: bool = False) -> str:
    if escalated:
        return msg_close_politely(lang)
    if lang == "hi":
        return "मैं केवल आपकी डिलीवरी से जुड़ी सहायता कर सकता हूँ। कृपया बताएं कि आप री-डिलीवरी, पता अपडेट या ऑर्डर के बारे में क्या चाहते हैं?"
    if lang == "hinglish":
        return "Main sirf aapki delivery se judi madad kar sakta hoon. Please batayein kya aapko naya delivery slot, address update ya cancellation chahiye?"
    if lang == "ta":
        return "நான் உங்கள் டெலிவரி தொடர்பான உதவிகளை மட்டுமே செய்ய முடியும். மறு டெலிவரி, முகவரி மாற்றம் அல்லது ஆர்டர் பற்றி தெரிவிக்கவும்."
    return "I can only assist with resolving your delivery. Would you like to schedule a reattempt, update your address, switch to prepaid, or cancel the order?"


def msg_no_promise(lang: LanguageCode, escalated: bool = False) -> str:
    if lang == "hi":
        base = "क्षमा करें, मैं किसी भी प्रकार की छूट, रिफंड या मुफ़्त डिलीवरी का वादा नहीं कर सकता।"
        extra = " इस विषय में ऑपरेशंस टीम आपको सहायता करेगी।" if escalated else " आप चाहें तो नया डिलीवरी समय चुन सकते हैं, प्रीपेड पर स्विच कर सकते हैं या ऑर्डर वापस कर सकते हैं।"
        return base + extra
    if lang == "hinglish":
        base = "Sorry, main kisi discount, refund ya free delivery ka promise nahi kar sakta."
        extra = " Hamari operations team aage check karegi." if escalated else " Aap chahein toh naya delivery slot, online prepaid ya return (RTO) choose kar sakte hain."
        return base + extra
    if lang == "ta":
        base = "மன்னிக்கவும், என்னால் தள்ளுபடி, பணத்தைத் திருப்பித் தருதல் அல்லது இலவச டெலிவரிக்கு உறுதியளிக்க முடியாது."
        extra = " எங்கள் செயல்பாட்டு குழு உதவும்." if escalated else " மறு டெலிவரி, ப்ரீபெய்ட் அல்லது ஆர்டர் ரத்து ஆகியவற்றைத் தேர்ந்தெடுக்கலாம்."
        return base + extra
    base = "I am unable to offer or promise any discount, refund, or fee waiver."
    extra = " Our operations team will follow up if needed." if escalated else " However, we can schedule a reattempt, switch to prepaid, or cancel the order if you prefer."
    return base + extra


def msg_reminder(lang: LanguageCode, brand: str) -> str:
    if lang == "hi":
        return f"अनुस्मारक: आपका {brand} ऑर्डर डिलीवरी के लिए प्रतीक्षारत है। कृपया अपनी पसंदीदा तारीख/समय या निर्देश साझा करें।"
    if lang == "hinglish":
        return f"Reminder: Aapka {brand} order delivery ke liye pending hai. Please batayein hum ise kab deliver karein ya kya madad karein?"
    if lang == "ta":
        return f"நினைவூட்டல்: உங்கள் {brand} ஆர்டர் டெலிவரிக்காக காத்திருக்கிறது. விருப்பமான தேதி/நேரத்தைத் தெரிவிக்கவும்."
    return f"Gentle reminder regarding your {brand} shipment: please reply with your preferred delivery date/slot or instructions so we can assist you."


def msg_tms_failure_escalated(lang: LanguageCode) -> str:
    if lang == "hi":
        return "क्षमा करें, अभी सिस्टम में आपका अनुरोध अपडेट नहीं हो सका। मैंने यह केस अपनी ऑपरेशंस टीम को भेज दिया है।"
    if lang == "hinglish":
        return "Sorry, abhi system update complete nahi ho paya. Maine aapka case hamari operations team ko forward kar diya hai."
    if lang == "ta":
        return "மன்னிக்கவும், தற்போது கணினியில் புதுப்பிக்க முடியவில்லை. எங்கள் செயல்பாட்டு குழுவிடம் இதைப் பகிர்ந்துள்ளோம்."
    return "Sorry, we could not confirm this update in our delivery system right now. I have escalated your shipment to our operations desk for priority handling."
