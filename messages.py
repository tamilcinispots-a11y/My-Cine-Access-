def bilingual(tamil, english):
    return f"{tamil}\n\n{english}"

WELCOME = bilingual(
    "உங்கள் Referral Link-ஐ நண்பருக்கு அனுப்புங்கள். உங்கள் நண்பர் அந்த Link மூலம் நமது Bot-ஐ முதல் முறையாக Start செய்தால் மட்டுமே உங்களுக்கு Direct File Channel Join Link கிடைக்கும்.\n\nஒரே நண்பரை மீண்டும் Referral செய்ய முடியாது. ஒவ்வொரு முறையும் புதிய நண்பர் தேவை.",
    "Share your referral link with a friend. You will receive the Direct File Channel Join Link only when your friend starts our bot for the first time using your referral link.\n\nYou cannot refer the same friend again. A different new friend is required each time."
)
REFERRAL_DONE = bilingual(
    "Referral வெற்றிகரமாக உறுதி செய்யப்பட்டது! இப்போது Official Channel-ல் Join செய்யுங்கள். Join Request அனுப்பிய பிறகு இந்த Bot-க்கு திரும்பி Try Again அழுத்துங்கள்.",
    "Referral successfully verified! Now join the Official Channel. After submitting the join request, return to this bot and tap Try Again."
)
OFFICIAL_PENDING = bilingual(
    "உங்கள் Official Channel Request இன்னும் Approve ஆகவில்லை. தனி Approval Bot Request-ஐ Approve செய்த பிறகு Try Again அழுத்துங்கள்.",
    "Your Official Channel request has not been approved yet. After the separate approval bot approves it, tap Try Again."
)
OFFICIAL_OK = bilingual(
    "Official Channel Membership சரிபார்க்கப்பட்டது. இப்போது Direct File Channel-ல் Join Request அனுப்புங்கள். Admin Approve செய்த பிறகுதான் உள்ளே செல்ல முடியும்.",
    "Official Channel membership verified. Now submit a join request to the Direct File Channel. You can enter only after the admin approves it."
)
FILE_PENDING = bilingual(
    "உங்கள் File Channel Request Admin Approval-க்காக காத்திருக்கிறது. 30 நாள் கணக்கு Request அனுப்பிய நேரத்திலிருந்தே தொடங்கும்.",
    "Your File Channel request is waiting for admin approval. The 30-day validity period starts when the request is submitted."
)
STATUS_INCOMPLETE = bilingual(
    "உங்கள் Referral / Join செயல்முறை இன்னும் முடிவடையவில்லை. கீழே உள்ள வழிமுறையைப் பின்பற்றுங்கள்.",
    "Your referral / joining process is not completed yet. Please follow the instructions below."
)
