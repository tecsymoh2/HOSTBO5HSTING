"""Approved Martian Host apps (from the API docs page). Buyers fill `keys`; `fixed` values are sent automatically."""
def A(name, repo, desc="", keys=(), fixed=None, prefixes=None):
    hints = {}
    for k in keys:
        if "SESSION" in k: hints[k] = "Paste the session ID from the app's pair code page."
        elif "NUMBER" in k: hints[k] = "Your WhatsApp number with country code, no + sign."
    return {"name": name, "repo": repo, "description": desc, "category": "WhatsApp", "keys": list(keys),
            "hints": hints, "prefixes": prefixes or {}, "versions": [], "fixed": fixed or {}}

APPS = [
 A("CypherX", "https://github.com/TristanCage/CypherX", "CypherX WhatsApp bot.", ["SESSION_ID"], prefixes={"SESSION_ID": ["XPLOADER-BOT:~", "CYPHER-X:~"]}),
 A("Jexploit", "https://github.com/Kevintech-hub/Jexploit-Bot", "Advanced WhatsApp bot made in Uganda."),
 A("BATMAN MD", "https://github.com/Nabaikabaia/Batman-md.git", "A powerful multi-device WhatsApp bot by NABEES TECH.", ["OWNER_NUMBER"],
   {"PREFIX": ".", "BOT_NAME": "BATMAN MD", "NEWSLETTER_JID": "120363367299421766@newsletter", "NEWSLETTER_NAME": "BATMAN MD"}),
 A("Vesper-Xmd", "https://github.com/Kevintech-hub/Vesper-Xmd", "Advanced automation WhatsApp bot from Uganda."),
 A("Nexus-MD", "https://github.com/devwhitewizard/nexus-v1md", "Multi-functional WhatsApp automation bot with smart tools and utilities."),
 A("HAYWHY_MDXV2", "https://github.com/HayMosh1116/HAYWHY_BOTV2", "HAYMOSH MDX: powerful WhatsApp automation and integration with enhanced security and reliability.", ["OWNER_NUMBER"]),
 A("Savage Tech", "https://github.com/tysavage163/Savage-Tech", "Multi-purpose WhatsApp bot with AI chat, media downloading, audio effects and group management.", ["SESSION_ID"]),
 A("ULTRA GURU MD", "https://github.com/GuruhTech/ULTRA-GURU", "Multi-device WhatsApp bot by GURUTECH: AI chat, downloaders, group tools, stickers and games.", ["SESSION"], {"DEVICE": "default"}),
 A("June-X Ultra", "https://github.com/Vinpink2/June-Ultra", "JuneX bots.", ["SESSION_ID"]),
 A("WOLFBOT", "https://github.com/WOLVAREX/silentwolf", "Silent Wolf."),
 A("FOXY-BOT", "https://github.com/WOLVAREX/FOXY", "Cunning."),
 A("Miss Chatra", "https://github.com/JusticeTechSystem/miss-chatra", "Multifunctional bot with a plugin marketplace and over 600 commands."),
 A("ASTRA X", "https://github.com/xtream33/Astral-X", "Advanced WhatsApp bot with account management, downloads from any site and 300+ commands.", ["SESSION_ID", "BOT_OWNER"]),
 A("JOKER-MD", "https://github.com/bigbosssunzy/JOKER-MD", "Autoview status, anti-delete, downloaders, AI features, anti-call, auto react and group management.", ["SESSION_ID", "OWNER_NUMBER"]),
 A("King Md", "https://github.com/sesco001/KING-MD", "A champion of automation by makamesco nexus tech.", ["DEV", "CODE", "SESSION", "APP_NAME"]),
 A("BotifyX", "https://github.com/Stark-iindustries/BotifyX", "A WhatsApp bot, still in development and ready to use."),
 A("BLACK HAT MD", "https://github.com/clevertechnexus2/black-hat-md", "Multi-device WhatsApp bot built by Clever Tech.", ["SESSION_ID"],
   {"MODE": "public", "TIME_ZONE": "Africa/Nairobi", "AUTO_LIKE_STATUS": "true", "AUTO_READ_STATUS": "true"}),
 A("POPKID MD", "https://github.com/popkidultra/POPKID-BOT", "Smart WhatsApp assistant with automation, AI tools, entertainment and media features.", ["SESSION_ID"]),
 A("VANGUARD MD", "https://github.com/mradminblue/vanguardmd", "Multi-session WhatsApp bot powered by Baileys.", ["SESSION_ID"], {"NODE_ENV": "production"}),
 A("Pretty MD", "https://github.com/xhyphertech/Pretty-md", "Automate your WhatsApp in a simple way."),
 A("Anime-Md", "https://github.com/jamesmodz/Anime-Md", "Anime MD by jamesmodz with hijack group command.", ["SESSION_ID", "OWNER_NUMBER", "OWNER_NAME", "GITHUB_TOKEN"],
   {"PREFIX": ".", "BOT_NAME": "Anime Md", "AUTO_RECORDING": "false", "AUTO_TYPING": "false", "AUTO_RECORD_TYPE": "false", "AUTO_READ": "false",
    "AUTO_BIO": "true", "ANTI_92": "false", "AUTO_VIEW_STATUS": "false", "WELCOME": "true", "AUTO_REACT": "false", "AUTO_LIKE_STATUS": "true",
    "FONT_STYLE": "bold", "NEWSLETTER_JID": "120363287352245413@newsletter", "NEWSLETTER_NAME": "ᴀɴɪᴍᴇ ᴍᴅ",
    "GITHUB_OWNER": "jamesmodz", "GITHUB_REPO": "news", "GITHUB_BRANCH": "main"}),
 A("BLACK HAT-MD", "https://github.com/clevertechn/black-hat-md", "Multi-device WhatsApp bot built by Clever Tech.", ["SESSION_ID"],
   {"PREFIX": ".", "LANGUAGE": "en", "AUTO_VIEW_STATUS": "true", "AUTO_LIKE_STATUS": "false", "AUTO_READ": "false", "AUTO_TYPING": "false",
    "AUTO_RECORDING": "false", "ALWAYS_ONLINE": "false", "ANTI_DELETE": "false", "AUTO_REACT": "false", "WA_PREFER_PERSISTED_AUTH": "true", "WA_KEEPALIVE_MS": "30000"}),
 A("MAXX~XMD", "https://github.com/Carlymaxx/maxxtechxmd", "Powerful Kenyan WhatsApp multi-device bot built with Baileys.", ["SESSION_ID"],
   {"NPM_CONFIG_PRODUCTION": "false", "NODE_MODULES_CACHE": "false"}),
 A("HAYWHY_APEX", "https://github.com/HayMosh1116/HAYWHY_MDX_BOT", "HAYWHY APEX WhatsApp bot.", ["SESSION_ID", "OWNER_NUMBER"],
   {"PREFIX": ".", "OWNER_NAME": "\u200e\u2068👾𝒟𝐸𝒱-𝐻𝒜𝒴𝒲𝐻𝒴//𝒯𝐸𝒞𝐻🤖\u2069", "DEVELOPER_NUMBER": "2349122761580", "DEVELOPER_ALERTS": "false", "BOT_MODE": "public"}),
 A("PRIMACY-SPX-ULTRA", "https://github.com/Karl-tech665/PRIMACY-SPX-ULTRA", "Multi-session WhatsApp bot with AI, group management, media downloading and automation.", ["SESSION_ID"],
   {"OWNER_NAME": "PRIME", "BOT_MODE": "PUBLIC", "PREFIX": ".", "SESSION_DIR": "./session"}),
A("STACY-XMD", "https://github.com/tecsymoh2/STACY-XMD", "Stacy XMD, a lightweight WhatsApp bot.", ["OWNER_NUMBER"], {"PREFIX": ".", "TIMEZONE": "Africa/Nairobi", "STARTUP_MESSAGE": "on"}),
A("LEE-TECHBOT-MD",  "https://github.com/leetech254/lee-techbot-md",
  "botName": "lee-techbot-md",
  "config": [
    {
      "key": "NODE_ENV",
      "value": "production"
    },
    {
      "key": "BOT_MODE",
      "value": "private"
    },
    {
      "key": "PREFIX",
      "value": "."
    },
    {
      "key": "PAIRING_WEB_ENABLED",
      "value": "manual"
    },
    {
      "key": "HEALTHCHECK_AUTO_PING",
      "value": "true"
    },
    {
      "key": "HEALTHCHECK_INTERVAL_MS",
      "value": "1200000"
    },
    {
      "key": "AUTH_DIR",
      "value": "/tmp/lee-techbot-auth"
    },
    {
      "key": "AUTH_STORE",
      "value": "postgres"
    },
    {
      "key": "AUTH_STORE_KEY",
      "value": "leetechbot/production/auth"
    },
    {
      "key": "AUTH_STORE_DEBOUNCE_MS",
      "value": "2000"
    },
    {
      "key": "AUTH_STORE_RETRIES",
      "value": "5"
    },
    {
      "key": "AUTH_STORE_RETRY_DELAY_MS",
      "value": "30000"
    }
  ]
}'
]
