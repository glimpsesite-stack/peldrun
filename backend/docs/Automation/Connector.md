# الدليل الشامل لمطوري Peldrun: إنشاء مكوّن اتصال (Connector) جديد من الصفر

**الغرض:** هذا الدليل موجه لأي مبرمج جديد ينضم لمشروع Peldrun ويريد إنشاء دعم لقناة اتصال جديدة (مثل: WhatsApp، Slack، Discord، إلخ). تم استخلاصه من التجربة العملية لبناء مكوّن MAX للاتصال (أكثر من 30 جلسة تصحيح).

---

## 1. المخطط الشجري للملفات (File Tree)

عند إنشاء مكوّن اتصال جديد (سنسميه `<channel>` بدلاً من max)، يجب عليك إنشاء أو تعديل الملفات التالية بالترتيب:

```text
backend/
├── omweb/
│   ├── automation/
│   │   ├── connectors/
│   │   │   └── bundled/
│   │   │       └── <channel>/                 <-- [جديد] مجلد القناة الجديدة
│   │   │           ├── __init__.py            <-- [جديد] ملف تفريغي (فارغ)
│   │   │           ├── connector.py           <-- [جديد] المنطق الأساسي للاتصال (استقبال/إرسال)
│   │   │           ├── api_client.py          <-- [جديد] (اختياري) عميل HTTP للـ API الخارجي
│   │   │           └── manifest.json          <-- [جديد] التعريف والصلاحيات
│   │   │
│   │   ├── adapters/
│   │   │   └── channels/
│   │   │       └── <channel>.py               <-- [جديد] غلاف (Wrapper) لربط المكون بالنظام
│   │   │
│   │   ├── builtins/
│   │   │   └── integrations/
│   │   │       └── <channel>/                 <-- [جديد] العقد (Nodes) الخاصة بالقناة
│   │   │           ├── __init__.py            <-- [جديد] تسجيل العقد
│   │   │           ├── definition.py          <-- [جديد] واجهة الإرسال
│   │   │           └── executor.py            <-- [جديد] الكود الذي ينفذ الإرسال فعلياً
│   │   │
│   │   └── application/
│   │       └── connections/
│   │           └── test.py                    <-- [تعديل] إضافة اسم القناة للدالة _infer_channel_kind
│   │
│   ├── ports/
│   │   └── channel.py                         <-- [تعديل] إضافة اسم القناة إلى ChannelKind
│   │
│   └── main.py                                <-- [تعديل] تسجيل المكون والعقد في النظام
│
└── scripts/                                   <-- [اختياري] سكربتات مساعدة للاختبار
    └── debug_<channel>_raw.py
```

---

## 2. الخطوات التفصيلية للإنشاء من الصفر

### الخطوة 1: تعديل `ports/channel.py`
يجب أن يعرف النظام أن هناك قناة جديدة. ابحث عن `ChannelKind` وأضف اسم قناتك:
```python
ChannelKind = Literal[
    "telegram",
    "email",
    "webhook",
    "max",       # <-- أضف قناتك هنا
    "fake",
]
```

### الخطوة 2: تعديل `application/connections/test.py`
النظام يحتاج لمعرفة كيفية استنتاج نوع القناة من اسم الحزمة (package key). ابحث عن دالة `_infer_channel_kind` وأضف شرطاً:
```python
def _infer_channel_kind(package_key: str) -> str | None:
    pk = package_key.lower()
    if "telegram" in pk:
        return "telegram"
    if "email" in pk or "imap" in pk:
        return "email"
    # ...
    if "اسم_قناتك" in pk:      # <-- أضف هذا السطر
        return "اسم_قناتك"     # <-- وهنا
    return None
```

### الخطوة 3: إنشاء `manifest.json`
هذا هو الملف **الأكثر أهمية**، وأي خطأ فيه سيمنع المكون من الظهور في الواجهة. يجب أن يطابق البنية التالية بدقة:

```json
{
  "id": "اسم_قناتك",
  "name": "اسم القناة للعرض",
  "version": "1.0.0",
  "api_contract": "peldrun.connector.v1",
  "runtime": {
    "type": "python",
    "entry_point": "omweb.automation.connectors.bundled.اسم_قناتك.connector:اسم_الكلاس"
  },
  "auth": {
    "type": "api_key",
    "fields": [
      {
        "key": "access_token",
        "label": "Access Token",
        "required": true,
        "secret": true,
        "type": "password",
        "description": "التوكن الخاص بالقناة."
      }
    ]
  },
  "capabilities": {
    "inbound_events": ["message.received"],
    "outbound_actions": ["message.send"],
    "modes": ["polling"]
  },
  "permissions": {
    "network": true,
    "filesystem": false
  }
}
```

**تحذيرات حرجة (من تجربتنا):**
- **لا تستخدم `config`** في المستوى الأعلى (الـ parser يرفضه). ضع كل الحقول داخل `auth.fields`.
- **لا تستخدم `auth.type: "custom"` أو `mixed`**. استخدم فقط: `api_key`, `bot_token`, `username_password`, `oauth2`, `none`.
- **حقل `entry_point`** يجب أن ينتهي بـ `module:ClassName` (مفصولان بنقطتين).

### الخطوة 4: إنشاء `connector.py`
هذا الملف يحتوي على الكلاس الذي يدير الاتصال (بدء التشغيل، الإرسال، الاستقبال). يجب أن يحتوي على الدوال التالية:

```python
class YourConnector:
    async def initialize(self, config: dict) -> None:
        # يقرأ التوكن والإعدادات من config
        # يبني الـ HTTP client هنا
        pass

    async def health(self) -> dict:
        # يختبر الاتصال (مثل استدعاء /me)
        return {"ok": True}

    async def send(self, params: dict) -> dict:
        # يرسل رسالة بناءً على params["payload"]
        # يعيد: {"external_message_id": "..."} أو {"error_code": "..."}
        pass

    async def fetch_inbound(self, params: dict) -> dict:
        # يجلب الرسائل الجديدة
        # يعيد: {"messages": [{"external_message_id": "...", "sender_external_id": "...", "content": "...", ...}]}
        pass

    async def shutdown(self) -> None:
        # يغلق الـ HTTP client
        pass
```

**قواعد هامة (من تجربة MAX):**
1. **`fetch_inbound` يجب أن يعيد النتيجة فوراً** (Short Polling). لا تجعل الـ API ينتظر 30 ثانية (Long Polling)، لأن `ConnectorPoller` لديه مهلة قصيرة وسيعتبر الاتصال فاشلاً.
2. **يجب تجاهل الرسائل الصادرة من البوت نفسه** (`sender.is_bot == True`) لتجنب حلقات لا نهائية.
3. **الـ `external_message_id`** يجب أن يكون فريداً لكل رسالة (مثل `mid.xxx`).

### الخطوة 5: إنشاء `adapters/channels/<channel>.py`
هذا الملف هو "غلاف" (Wrapper) يربط `connector.py` بنظام المحادثات (`ChannelPort`). يقوم بتحويل الاستدعاءات عبر RPC (`runtime.call`) إلى الـ Subprocess. (يمكنك نسخ `max.py` أو `telegram.py` وتعديل أسماء القنوات).

### الخطوة 6: إنشاء `builtins/integrations/<channel>/` (عقد الإرسال)
هذه هي العقد (Nodes) التي تظهر في محرر الأتمتة.
1. **`definition.py`:** تعريف العقدة (يظهر للمستخدم حقول: connection_id، chat_id، text).
2. **`executor.py`:** الكود الذي يستدعي `enqueue_delivery` ليضع الرسالة في صندوق الصادر (Outbox).
3. **`__init__.py`:** دالة `register_<channel>_nodes` لتسجيل العقدة.

### الخطوة 7: تعديل `main.py` (نقطة الالتقاء)
هذا هو الملف الذي يربط كل شيء:
1. استيراد وتسجيل العقدة: `register_<channel>_nodes(_node_catalog)`
2. بناء القناة: `_your_channel = YourChannel(runtime=..., package_resolver=...)`
3. إضافتها إلى `_resolve_channel`:
   ```python
   if kind == "اسم_قناتك":
       return _your_channel
   ```
4. إضافة الـ Webhook Router (إن وجد): `app.include_router(your_webhook_router)`

---

## 3. المشاكل الشائعة التي ستواجهك (من تجربة MAX)

| المشكلة | السبب | الحل |
|---------|-------|------|
| المكون لا يظهر في `/connectors` | خطأ في `manifest.json` (مثل استخدام `config`) | طابق `manifest.json` مع `telegram/manifest.json` |
| `Unknown recipient` عند الإرسال | إرسال `chat_id` في الـ JSON بدلاً من URL | استخدم `params=...` في `httpx` بدلاً من `json=...` |
| `[SSL: CERTIFICATE_VERIFY_FAILED]` | القناة تستخدم CA غير موثوق | أضف خيار `ca_bundle_path` إلى `MaxApiClient` |
| `requires permissions the operator has not granted` | الصلاحيات غير معطاة | استدعِ `grant_permissions` أو استخدم `fix_max_permissions.py` |
| رسائل لا تصل | Long Polling يسبب Timeout | استخدم Short Polling (`timeout_seconds=1`) |
| `(no output yet)` | الـ Run فشل في المنتصف | افحص `outbox` لترى سبب رفض الإرسال |

---

## 4. اختبار المكون (Testing Strategy)

قبل أن تدمجه في النظام، اختبره بمعزل:
1. **اختبار الـ Token:** اكتب سكربت صغير يستدعي `health()` ليتأكد من صحة التوكن.
2. **اختبار الـ Raw Response:** اكتب سكربت يطبع `fetch_inbound()` كـ JSON خام لترى شكل البيانات القادمة.
3. **اختبار الإرسال:** استخدم سكربت `test_<channel>_send.py` ليرسل رسالة مباشرة إلى المستخدم.
4. **الاختبار التكاملي:** أنشئ أتمتة `trigger -> send` في المحرر، وأرسل رسالة حقيقية من التطبيق لترى الرسالة تخرج.

---

## 5. الخلاصة والنصائح الذهبية

- **لا تعتمد على التخمين:** دائماً اقرأ `manifest.json` و`connector.py` لمكون موجود (مثل telegram) وانسخ نمطه.
- **افحص السجلات (Logs) فوراً:** استخدم `Get-Content backend.log -Wait` لترى الأخطاء لحظة حدوثها.
- **افهم `Payload`:** كل API له شكل مختلف (بعضها يضع النص في `text`، وبعضها في `body`، وبعضها في `content`). افحص `raw_payload` لتعرف بالضبط كيف يرسل الـ API بياناته.
- **الاختبار التكاملي هو الحكم النهائي:** زر "Test" في المحرر لا يرسل رسائل حقيقية (بسبب `requires ExecutionServices`). الاختبار الحقيقي الوحيد هو إرسال رسالة من التطبيق نفسه.
