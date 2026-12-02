# **الخطة الهندسية الشاملة لمنصة PELDRUN Automation**

**الإصدار المقترح: 2.0 — Architecture & Implementation Blueprint**

هذه إعادة صياغة للخطة المرفقة، مع تصحيح القرارات التي ناقشناها، وإضافة عقود التكامل مع أنظمة PELDRUN الحالية، ومحرك Workflow عام، وخطة تنفيذ مستقلة المراحل، وشجرة ملفات جديدة، وأمثلة للكود، وتحديد التعديلات المطلوبة في الخلفية والواجهة الأمامية.

هناك نتيجة مهمة من فحص المستودع الحالي أثّرت في التصميم:

- **Memory:** يوجد نظام حديث تحت `backend/omweb/memory`، وله `MemoryService` وواجهات بحث وإدارة. لا ينبغي إنشاء ذاكرة موازية للأتمتة.
- **Knowledge Base:** الملفات الحالية موجودة داخل مساحة المشروع في `.peldrun/knowledge`، وهناك Router للرفع والعرض. لكن هذا لا يعني وجود محرك استرجاع دلالي جاهز لهذه الملفات؛ لذلك سنبني فهرسًا مشتقًا خاصًا بالاسترجاع داخل Automation عند الحاجة، دون نسخ الملفات الأصلية أو إنشاء Knowledge Base ثانية.
- **Notebook:** الدفاتر ملفات Markdown داخل مجلد `notebook/`، مع بيانات وصفية في `index.json`. يجب قراءتها من مصدرها الحالي، وعدم تعديلها من Automation.
- **Project Instructions:** توجد بالفعل في `backend/omweb/projects/project_prompting.py`.
- **Tasks:** يوجد `TaskManager` وواجهات قراءة وإنشاء وتغيير حالة المهام. لكن العمليات الحالية لا توفر كل ما نحتاجه، مثل التعليقات والتحديث العام؛ سنضيف التكامل والعمليات الناقصة بدل إنشاء نظام Tasks جديد.
- **LLM:** توجد بنية Provider Adapter و`LLMRequest` وFactory وRegistry تحت `backend/peldrun/llm`. لن ننشئ Dispatcher جديدًا، ولن نقرأ `models_vault.json` ونفسر إعداداته من جديد.

المراجع المباشرة للأجزاء التي فُحصت: [Memory Service](https://github.com/peldrun/peldrun/tree/main/backend/omweb/memory?utm_source=chatgpt.com)، [Project Tasks](https://github.com/peldrun/peldrun/blob/main/backend/omweb/projects/task_manager.py?utm_source=chatgpt.com)، [Project Knowledge](https://github.com/peldrun/peldrun/blob/main/backend/omweb/routers/project_knowledge.py?utm_source=chatgpt.com)، [Project Instructions](https://github.com/peldrun/peldrun/blob/main/backend/omweb/projects/project_prompting.py?utm_source=chatgpt.com)، [LLM Contracts](https://github.com/peldrun/peldrun/blob/main/backend/peldrun/llm/contracts.py?utm_source=chatgpt.com).

> ملاحظة نطاق: فحصت شجرة المستودع والملفات المرتبطة مباشرة بالتكامل، وليس كل ملف في المشروع. لذلك سأحدد الملفات الموجودة التي ثبتت صلتها، وأفصلها عن الملفات الجديدة المقترحة. أسماء بعض نقاط الربط النهائية ستُحسم في مرحلة التدقيق 0، وليس بالتخمين.

# **الجزء الأول: الرؤية والحدود المعمارية**

## **1. تعريف النظام**

PELDRUN Automation منصة مستقلة لتشغيل عمليات تلقائية ومستمرة بناءً على:

- جدول زمني.
- أحداث خارجية.
- أحداث داخلية من PELDRUN.
- شروط ومراقبة.
- تشغيل يدوي.
- نتائج عمليات أخرى.

تستطيع الأتمتة استخدام نماذج الذكاء الاصطناعي، ومصادر المعرفة، والموصلات، والإجراءات المسموحة، لكنها لا تعتمد على وجود محادثة مفتوحة أو Agent Workspace.

أمثلة الاستخدام:

| نوع الأتمتة        | مثال                                                   |
| ------------------ | ------------------------------------------------------ |
| Research           | البحث اليومي عن أخبار AI وإعداد تقرير                  |
| Customer Support   | استقبال بريد أو Telegram والرد بناءً على معرفة المشروع |
| Monitoring         | مراقبة موقع أو خدمة وإرسال إشعار عند التغيير           |
| Project Operations | إنشاء Tasks وتحديثها بناءً على أحداث                   |
| Notifications      | إرسال تنبيهات مجدولة                                   |
| Business Process   | معالجة طلب، مراجعة بياناته، طلب موافقة، ثم تنفيذ إجراء |

## **2. الأنظمة الثلاثة تظل مستقلة**

## **Chat System**

محادثة المستخدم مع النموذج.

Chat Sessions · Conversation History · Context

## **Agent Workspace**

مساحة عمل الوكيل لتنفيذ المهام التي يوجهه إليها المستخدم.

Agents · Tools · Skills · Extensions / MCP · Workspace

## **Automation Platform**

منصة تنفيذ مستقلة للأعمال المجدولة والمعتمدة على الأحداث.

Triggers · Workflows · Runtime · Connectors · Cases · Policies

Independent Runtime

**المشاركة تكون عبر عقود وخدمات محددة فقط، وليس عبر دمج دورات الحياة.**

قواعد ملزمة:

1. Automation لا تنشئ Chat Session.
2. Automation لا تشغّل Agent Workspace كبيئة تنفيذ مخفية.
3. Automation لا تعتمد على سجل محادثات المستخدم لتعمل.
4. لا تُرسل رسائل العملاء إلى نظام استخراج Memory الخاص بالمحادثات تلقائيًا.
5. لا تستخدم Agent Tools أو Skills أو MCP كطبقة التنفيذ الأساسية.
6. يمكنها الاستفادة من وظائف وخدمات محددة من الأنظمة الحالية عبر Adapters وواجهات صريحة.
7. فشل Automation لا يوقف Chat أو Agent، والعكس صحيح.

## **3. نطاق المنتج**

**داخل النطاق:**

- Global Automations وProject Automations.
- Workflow Engine عام.
- Scheduler وEvent Manager.
- Connector Platform.
- Connections وإدارة الأسرار.
- Project Context Resolver.
- Tasks Integration.
- Model Gateway.
- Customer Support / Cases.
- Approvals.
- Durable Execution وRecovery.
- Logs وMetrics وAudit.
- واجهة إدارة مستقلة.

**خارج النطاق في النواة الأولى:**

- نظام محادثات جديد.
- Agent Builder بديل.
- نظام Memory جديد.
- نظام Tasks جديد.
- محرر Workflow بصري معقد من أول مرحلة.
- نظام فرق موظفين كامل.
- توزيع تذاكر متقدم وSLA متعدد الفرق.
- تنفيذ كود Python عشوائي داخل Workflow.

# **الجزء الثاني: المعمارية العامة**

## **4. النمط المعماري**

أوصي بـ **Modular Monolith داخل عملية مستقلة**، مع حدود واضحة بين الوحدات، وليس Microservices متعددة.

السبب:

- التطبيق محلي Single-user في الاستخدام الأساسي.
- SQLite كافية كبداية مع كتابة متسلسلة وإدارة معاملات سليمة.
- عدد العمليات والخدمات الخارجية قابل للسيطرة.
- لا نحتاج Redis أو Kafka أو Kubernetes.
- يمكن فصل بعض الوحدات إلى عمليات مستقلة مستقبلًا دون إعادة كتابة المجال.

نستخدم:

- Domain-Driven Design لتحديد حدود المجال.
- Hexagonal Architecture لعزل الأنظمة الخارجية.
- Ports & Adapters للتكامل.
- Durable Workflow Execution.
- Transactional Inbox / Outbox.
- Explicit Policy Enforcement.
- Versioned Definitions.
- Schema-first API.
- Contract Testing.
- Observability من البداية.

**لا يعني هذا أن كل شيء سيكون داخل ملف أو خدمة واحدة.** بل يعني أن الوحدات مستقلة منطقيًا، لكن تُشغّل ضمن خدمة Automation واحدة في البداية.

## **5. مخطط العمليات**

**PELDRUN Frontend**

Automation UI · Project UI · Support Desk

**Next.js BFF**

Session Auth · CSRF · Project Authorization · Streaming Proxy

**Automation Service**

FastAPI · Domain · Application · API

**Trigger Layer**

Scheduler · Event Intake · Manual

**Execution Layer**

Queue · Runtime · Workflow Engine

**Policy Layer**

Permissions · Approvals · Budgets

**Integration Layer**

Connectors · Model · Project Adapters

**Automation Database**

Definitions · Events · Runs · Steps · Cases · Outbox · Audit

**PELDRUN Existing Backend**

Memory · Project Knowledge · Notebooks · Instructions · Tasks · LLM Infrastructure

**External Services**

Telegram · Email · Webhooks · Other Connectors

## **6. حدود المسؤولية**

| المكون            | المسؤولية                           | ما لا يفعله                              |
| ----------------- | ----------------------------------- | ---------------------------------------- |
| Automation API    | إدارة التعريفات والاتصالات والتشغيل | لا ينفذ Workflow بنفسه داخل HTTP Request |
| Trigger Manager   | تحويل الحدث إلى طلب تشغيل           | لا ينفذ خطوات Workflow                   |
| Scheduler         | تحديد مواعيد التشغيل                | لا يعرف تفاصيل Business Logic            |
| Durable Queue     | حجز الأعمال وتوزيعها                | لا يقرر صلاحية الإجراء                   |
| Workflow Engine   | تنفيذ الخطوات المعرّفة              | لا يتجاوز Policy                         |
| Context Resolver  | استرجاع المصادر المصرح بها          | لا يحمّل كل بيانات المشروع               |
| Model Gateway     | استدعاء النموذج                     | لا ينفذ قرارات خارجية                    |
| Policy Broker     | السماح أو الرفض أو طلب الموافقة     | لا يعتمد على قرار النموذج وحده           |
| Connector Runtime | استقبال وإرسال البيانات عبر القنوات | لا يعرف منطق الدعم الفني                 |
| Case Engine       | إدارة حالة العميل والرسائل          | لا يشغّل النموذج بنفسه                   |
| Outbox            | إرسال موثوق وتسجيل النتيجة          | لا ينشئ محتوى الرد                       |

## **7. التشغيل المحلي**

الخدمة المستقلة لا تعني أنها ستعمل عندما يكون الجهاز مغلقًا.

نحدد ثلاث حالات:

| الحالة                                     | السلوك               |
| ------------------------------------------ | -------------------- |
| واجهة PELDRUN مغلقة والخدمة الخلفية تعمل   | Automation مستمرة    |
| عملية Automation متوقفة أو الجهاز في Sleep | يتوقف التنفيذ مؤقتًا |
| الجهاز مغلق بالكامل                        | لا تنفيذ محلي        |

يجب دعم:

- تشغيل الخدمة تلقائيًا مع PELDRUN.
- تشغيلها كعملية مستقلة.
- اكتشاف توقفها.
- إعادة تشغيلها.
- منع تشغيل نسختين.
- إغلاق رشيق.
- استعادة Runs بعد إعادة التشغيل.

يمكن لاحقًا دعم Remote Runtime، لكنه ليس شرطًا في التصميم المحلي الأساسي.

# **الجزء الثالث: نموذج المجال والبيانات**

## **8. الكيانات الأساسية**

يجب فصل الكيانات التالية، وعدم دمجها في جدول واحد أو استخدام كيان واحد لأكثر من مسؤولية.

| الكيان             | المعنى                             |
| ------------------ | ---------------------------------- |
| Automation         | تعريف عملية تلقائية وإعداداتها     |
| AutomationVersion  | نسخة ثابتة من إعدادات الأتمتة      |
| WorkflowDefinition | مخطط خطوات التنفيذ                 |
| WorkflowVersion    | نسخة ثابتة من مخطط Workflow        |
| Trigger            | طريقة بدء التشغيل                  |
| Connection         | حساب أو اتصال بخدمة خارجية         |
| ConnectorPackage   | تعريف حزمة الموصل                  |
| Event              | حدث تم استقباله                    |
| Run                | محاولة تنفيذ Automation            |
| StepRun            | تنفيذ خطوة محددة                   |
| Approval           | طلب موافقة بشرية                   |
| Action             | إجراء خارجي أو داخلي مسموح         |
| Case               | مشكلة أو طلب مستمر لعميل           |
| Contact            | هوية العميل                        |
| CaseMessage        | رسالة واردة أو صادرة               |
| Delivery           | محاولة إرسال رسالة أو نتيجة خارجية |
| OutboxItem         | إجراء ينتظر التنفيذ الخارجي        |
| ContextReference   | مصدر استُخدم في تنفيذ معين         |
| AuditRecord        | سجل تغيير أو قرار                  |

### **العلاقات الأساسية**

`PROJECT_TASK` في الرسم يمثل مرجعًا إلى Tasks الحالية، وليس جدول Tasks جديدًا داخل Automation.

## **9. Automation Definition**

يجب أن تكون Automation قابلة للفهم والتحرير دون الحاجة إلى قراءة Prompt مخفي.

مثال تعريف:

```
{
  "name": "Daily AI News",
  "scope": {
    "type": "project",
    "project_id": "project-123"
  },
  "status": "enabled",
  "workflow_version": 1,
  "model": {
    "provider_id": "deepseek",
    "connection_id": "connection-1",
    "model_id": "deepseek-chat"
  },
  "triggers": [
    {
      "type": "schedule",
      "timezone": "Africa/Cairo",
      "expression": "0 9 * * *"
    }
  ],
  "context": {
    "sources": [],
    "max_tokens": 5000
  },
  "budgets": {
    "max_run_tokens": 8000,
    "max_daily_tokens": 30000
  }
}
```

هذا المثال يوضح شكلًا ممكنًا للتعريف، وليس Schema نهائيًا.

### **الحقول المهمة**

- `scope`: Global أو Project.
- `status`: Enabled أو Paused أو Disabled.
- `workflow_version`: النسخة المستخدمة.
- `model`: النموذج الافتراضي.
- `triggers`: مصادر التشغيل.
- `context`: مصادر المعرفة.
- `policies`: قواعد السماح والموافقة.
- `budgets`: حدود الاستهلاك.
- `concurrency`: قواعد التداخل.
- `failure_policy`: التعامل مع الفشل.
- `retention_policy`: الاحتفاظ بسجل التشغيل.
- `created_at`, `updated_at`: التوقيت.
- `revision`: التزامن المتفائل عند التعديل.

يجب أن يكون لكل Automation إصدار محفوظ. لا يجوز تعديل تعريف قديم بطريقة تجعل Runs السابقة غير قابلة لإعادة الفحص.

## **10. Workflow Definition**

الـ Workflow هو مخطط تنفيذ، وليس مجرد Prompt.

كل خطوة لها:

- ID ثابت.
- نوع.
- مدخلات.
- إعدادات.
- مخرجات محددة.
- شروط انتقال.
- سياسة إعادة محاولة.
- Timeout.
- صلاحيات مطلوبة.
- Version.

### **أنواع الخطوات**

| النوع     | الاستخدام                        |
| --------- | -------------------------------- |
| Trigger   | بداية العملية                    |
| AI Task   | تحليل أو تلخيص أو تصنيف أو توليد |
| Action    | تنفيذ إجراء مسموح                |
| Condition | اتخاذ فرع بناءً على نتيجة        |
| Transform | تحويل البيانات                   |
| Delay     | انتظار مدة محددة                 |
| Approval  | انتظار موافقة المستخدم           |
| Parallel  | تنفيذ عدة فروع                   |
| Merge     | تجميع النتائج                    |
| Loop      | تكرار محدود على مجموعة بيانات    |
| End       | إنهاء Workflow                   |

لا يجب تنفيذ Python أو JavaScript حر من داخل Workflow في النسخة الأساسية.

يمكن إضافة Custom Code Steps لاحقًا داخل Sandbox مع حدود موارد وصلاحيات منفصلة، وليس عبر `exec()` في عملية Automation.

### **مثال Workflow**

### **قواعد Workflow**

1. يجب التحقق من المخطط قبل حفظه.
2. يجب منع الدورات غير المنتهية.
3. يجب وضع حدود قصوى للـ Loop.
4. يجب التحقق من أن كل خطوة لها مدخلات صالحة.
5. يجب التحقق من أن كل Action لديه Permission.
6. يجب حفظ مخرجات كل خطوة.
7. يجب أن يكون Workflow Version ثابتًا لكل Run.
8. يجب أن تكون الخطوات قابلة للاستئناف.
9. يجب ألا يؤدي تعديل Workflow إلى تغيير تشغيل بدأ بالفعل.
10. يجب أن يكون هناك Dry Run قبل تفعيل التشغيل الفعلي.

## **11. Triggers**

توجد أربعة أنواع أساسية:

### **11.1 Schedule Trigger**

- Cron.
- Interval.
- One-time.
- Timezone.
- DST.
- Misfire Policy.
- Overlap Policy.
- Next Run.
- Last Run.

### **11.2 Event Trigger**

أمثلة:

- Telegram Message Received.
- Email Received.
- File Uploaded.
- Project Task Updated.
- Case Status Changed.
- External Webhook Received.

الحدث لا ينفذ Workflow مباشرة؛ بل ينشئ Event Record ثم يطلب Run.

### **11.3 Condition Trigger**

مثال:

"افحص الموقع كل ساعة، وإذا تغيرت صفحة الأسعار، أرسل إشعارًا."

في البداية يمكن تنفيذ Condition Trigger بواسطة Schedule + Condition Evaluation.

لا نحتاج محرك مراقبة منفصلًا.

### **11.4 Manual Trigger**

تشغيل المستخدم للأتمتة مباشرة، مع إمكانية إدخال بيانات تشغيل.

## **12. سياسة التداخل والتشغيل الفائت**

يجب أن تكون إعدادات التشغيل جزءًا من Automation Definition.

| السياسة         | السلوك                              |
| --------------- | ----------------------------------- |
| Allow Parallel  | السماح بأكثر من Run                 |
| Forbid Overlap  | تخطي التشغيل إذا كان السابق مستمرًا |
| Queue           | وضع التشغيل الجديد في الانتظار      |
| Replace Pending | استبدال التشغيل المنتظر بأحدث طلب   |

وسياسة التشغيل الفائت:

- `skip`: تجاهل التشغيل الفائت.
- `run_once`: تنفيذ مرة واحدة بعد عودة الخدمة.
- `catch_up`: تنفيذ كل المواعيد الفائتة ضمن حد أقصى.

لا تستخدم `now()` بدل وقت التشغيل الأصلي عند حساب مفاتيح Idempotency؛ يجب الاحتفاظ بـ `scheduled_for` الأصلي.

# **الجزء الرابع: Project Context Integration**

## **13. أهم وحدة في التكامل مع المشروع**

هذه الوحدة يجب أن تمنع تكرار البيانات، وتحدد ما الذي تستطيع Automation الوصول إليه.

اسمها:

`Project Context Resolver`

وهي ليست Memory جديدة ولا Knowledge Base جديدة.

تستقبل:

- Project ID.
- Automation ID.
- Run ID.
- Context Configuration.
- Query.
- Token Budget.
- Permission Set.

ثم تعيد مجموعة من المقاطع والمعلومات المصرح بها.

## **14. مصادر السياق**

## **Project Context Sources**

**1. Project Memory**

Existing System

- البحث في ذاكرة المشروع.
- احترام Scope.
- احترام إعدادات الذاكرة.
- حفظ مراجع النتائج.
- لا كتابة افتراضية من رسائل العملاء.

**2. Knowledge Base**

Existing Source

- قراءة الملفات الموجودة في `.peldrun/knowledge`.
- تحديد ملفات أو مجموعات محددة.
- إنشاء فهرس مشتق عند الحاجة.
- عدم نسخ أو تعديل الملفات الأصلية.

**3. Notebooks**

Existing Source

- اختيار Notebook محدد.
- قراءة ملفات Markdown.
- استخدام العنوان والوصف من `index.json`.
- تجاهل المراجع المكسورة.
- عدم تعديل Notebook أو `index.json`.

**4. Project Instructions**

Existing Source

- تفعيل أو تعطيل حسب إعداد Automation.
- احترام حد الطول.
- عدم السماح لها بتجاوز System Safety.

**5. Tasks**

Existing System

- قراءة المهام.
- استرجاع المهام المرتبطة بالحالة.
- الاستفادة من الحالة الحالية في اتخاذ القرار.
- تنفيذ عمليات كتابة عند السماح.

## **15. إعداد مصادر السياق لكل Automation**

يجب أن تكون واجهة Context Sources قابلة لاختيار مصادر مختلفة.

مثال:

```
{
  "sources": [
    {
      "type": "project_memory",
      "enabled": true,
      "scope": "project",
      "max_results": 5
    },
    {
      "type": "project_knowledge",
      "enabled": true,
      "document_ids": ["doc-1", "doc-2"],
      "max_results": 8
    },
    {
      "type": "notebook",
      "enabled": true,
      "notebook_ids": ["notebook-1"]
    },
    {
      "type": "project_instructions",
      "enabled": true
    },
    {
      "type": "project_tasks",
      "enabled": false
    }
  ],
  "max_context_tokens": 5000
}
```

يجب ألا يُسمح للنموذج بتغيير هذا الإعداد أثناء التشغيل.

## **16. Knowledge Retrieval دون بناء Knowledge Base ثانية**

هنا نحتاج قرارًا دقيقًا.

في المستودع الحالي، Knowledge Base هي ملفات في مساحة المشروع وليست نظام فهرسة واسترجاع موحدًا مستقلًا. لذلك الحل:

**Existing Project Knowledge Files**

.peldrun/knowledge

**Automation Knowledge Indexer**

فهرس مشتق · لا يملك الملفات الأصلية

**Automation Retrieval**

Search · Rank · Token Budget · Source References

**Context Resolver**

الفهرس المشتق يحتفظ بـ:

- Source ID.
- File Path.
- File Hash.
- Modified Time.
- Extracted Text.
- Chunks.
- Page References.
- Index Version.
- Status.

عند تغير الملف يعاد فهرسة الوثيقة المتغيرة فقط.

عند حذف الملف أو عدم إمكانية الوصول إليه، تصبح الوثيقة `unavailable` أو `deleted` وفق الحالة، ولا يستمر النظام في تقديم معلومات قديمة دون توضيح.

### **أنواع الفهرسة**

النسخة الأولى:

- SQLite FTS5.
- Chunking بحسب العناوين والصفحات.
- دعم Unicode.
- تطبيع عربي.
- حفظ مرجع كل Chunk.

لاحقًا:

- Embeddings اختيارية.
- Vector Search.
- Hybrid Retrieval.
- Reranking.

لا تجعل Vector DB شرطًا لتشغيل أول إصدار.

### **ملاحظة مهمة**

لا ننسخ الملفات الأصلية من مشروع إلى Automation. نحفظ النص المشتق والفهرس فقط، مع إمكانية إعادة البناء من المصدر.

أما الملفات التي يرفعها المستخدم مباشرة إلى Automation، فيمكن تخزينها في مجلد خاص بها، وتكون لها دورة حياة مستقلة.

## **17. Context Provenance**

كل معلومة تُمرر للنموذج يجب أن يكون لها مرجع.

مثال:

```
{
  "source_type": "project_knowledge",
  "source_id": "knowledge-doc-12",
  "chunk_id": "chunk-8",
  "project_id": "project-123",
  "content_hash": "sha256:...",
  "retrieved_at": "2026-12-02T10:00:00Z"
}
```

ويجب حفظ المراجع المستخدمة في Run حتى نستطيع معرفة:

- ما الذي قرأه النموذج؟
- أي نسخة من الملف؟
- هل تغير المصدر لاحقًا؟
- هل الرد كان مستندًا إلى مصدر موجود وقت التنفيذ؟
- هل الاستشهاد صحيح من ناحية المرجع؟

**وجود المرجع لا يثبت أن الرد مدعوم به.** لذلك نحتاج Evaluations لجودة الاستشهادات، وليس فقط التحقق من وجود IDs.

# **الجزء الخامس: Model Integration**

## **18. الاستفادة من البنية الحالية**

لن نكتب:

- Provider Catalog بديلًا.
- Provider Registry بديلًا.
- Provider Factory بديلًا.
- Model Vault Parser جديدًا.
- Model Dispatcher ثانيًا.

الموجود بالفعل تحت `backend/peldrun/llm` يشمل:

- `contracts.py`
- `request.py`
- `client.py`
- `providers/factory.py`
- `providers/registry.py`
- Capability Resolution.

المطلوب بناء Adapter يربط Automation بهذه البنية.

## **19. Model Gateway Contract**

```
from typing import Protocol, Any
from pydantic import BaseModel


class ModelSelection(BaseModel):
    provider_id: str
    connection_id: str | None = None
    model_id: str


class StructuredGenerationRequest(BaseModel):
    model: ModelSelection
    system_prompt: str
    user_prompt: str
    output_schema: dict[str, Any]
    max_output_tokens: int
    timeout_seconds: int


class StructuredGenerationResult(BaseModel):
    output: dict[str, Any]
    input_tokens: int | None = None
    output_tokens: int | None = None
    provider_request_id: str | None = None


class ModelGateway(Protocol):

    async def generate_structured(
        self,
        request: StructuredGenerationRequest,
    ) -> StructuredGenerationResult:
        ...
```

هذا العقد مستقل عن تفاصيل المزود.

### **طريقة الربط**

هناك خياران:

1. استدعاء `peldrun.llm` داخل Automation Process باعتباره مكتبة مشتركة، إذا أمكن حل الإعدادات والاتصالات بأمان دون تكرار Dispatcher.
2. إنشاء Model Bridge داخل Backend الحالي، يستقبل طلبًا موثقًا ويستخدم البنية الحالية ثم يعيد نتيجة منظمة.

**أوصي بالبدء بفحص الخيار الأول، لكن لا أعتمد أيًا منهما قبل تحديد نقطة الاستدعاء الحالية في الـ Dispatcher.**

إذا كانت البنية الحالية مرتبطة بـ Chat أو Agent lifecycle، نستخدم Bridge. لا نجبر Automation على استيراد دورة حياة Chat.

## **20. اختيار النموذج**

يجب أن تسمح Automation بإعداد:

- نموذج افتراضي للأتمتة.
- نموذج لكل AI Step عند الحاجة.
- Reasoning Effort إن كان مدعومًا.
- Maximum Output Tokens.
- Timeout.
- Temperature.
- Structured Output Capability.
- Budget.

لا نسمح باختيار نموذج Embedding كنموذج رد.

ولا نضع أسرار المزودين داخل Automation DB.

## **21. تكلفة النموذج**

يجب أن يكون لكل Run:

- Input Tokens.
- Output Tokens.
- Model ID.
- Provider ID.
- Usage Source.
- Estimated Cost عند توفر السعر.
- Budget Consumption.

يجب تجنب العد المزدوج بين Automation Usage Ledger والسجل الحالي.

أفضل تصميم:

- Automation تحتفظ بسجل تشغيل خاص بها.
- Model Gateway يعيد Usage الموثق.
- إذا كان هناك Usage Ledger مركزي في PELDRUN، نربط إليه عبر عقد موحد أو Event.
- لا نحسب استهلاكًا تقديريًا ونقدمه كأنه استهلاك مؤكد.

# **الجزء السادس: Connectors Platform**

## **22. الفرق بين Provider وConnector**

| Provider                         | Connector                |
| -------------------------------- | ------------------------ |
| يقدم نموذج ذكاء اصطناعي          | يربط خدمة خارجية         |
| Request / Response               | Inbound / Outbound       |
| اختيار Model                     | اختيار Connection        |
| لا يدير عادةً Event Subscription | يدير الأحداث والاشتراكات |
| لا يدير قناة العميل              | يدير قناة الاتصال        |

لا نعيد استخدام Provider Runtime باعتباره Connector Runtime.

يمكن إعادة استخدام أساليب إدارة الحزم والتثبيت والإصدارات إذا كانت مناسبة، لكن دورة حياة Connector مختلفة.

## **23. مكونات Connector Platform**

1. Connector Package.
2. Connector Manifest.
3. Connector SDK.
4. Connector Registry.
5. Connector Host.
6. Connection Manager.
7. Event Subscription Manager.
8. Connector Supervisor.
9. Health Monitoring.
10. Capability Permission System.

### **Connector Manifest**

مثال:

```
{
  "id": "telegram",
  "name": "Telegram",
  "version": "1.0.0",
  "api_contract": "peldrun.connector.v1",
  "runtime": {
    "type": "python",
    "entry_point": "telegram_connector:Connector"
  },
  "auth": {
    "type": "bot_token"
  },
  "capabilities": {
    "inbound_events": [
      "message.received"
    ],
    "outbound_actions": [
      "message.send"
    ],
    "modes": [
      "polling"
    ]
  },
  "permissions": {
    "network": true,
    "filesystem": false
  }
}
```

## **24. Connector Runtime**

لا يُشغّل Connector خارجي داخل عملية Automation الرئيسية.

يعمل في Process منفصل، ويتواصل من خلال JSON-RPC 2.0 عبر STDIO أو IPC مضبوط.

يجب دعم:

- Startup.
- Health Check.
- Graceful Stop.
- Restart.
- Timeouts.
- Resource Limits.
- Permission Validation.
- Version Compatibility.
- Structured Logs.

### **لا نثق بحزمة Connector**

كل حزمة خارجية تعتبر كودًا غير موثوق.

يجب فحص:

- Hash أو Signature.
- Manifest.
- Dependencies.
- Permissions.
- Network Access.
- Filesystem Access.
- Runtime Compatibility.

ولا نعتبر وجود Permission في Manifest دليلًا على أن الحزمة آمنة؛ يجب أن تفرضها بيئة التشغيل قدر الإمكان.

## **25. Connections**

Connection تمثل حسابًا أو اعتمادًا فعليًا لخدمة.

مثال:

- Telegram Bot.
- Email Account.
- SMTP Account.
- Webhook Endpoint.

يمكن أن تكون:

- Project-scoped.
- Global-scoped.

ولا نمنع مشاركة اتصال بين مشروعين بصورة مطلقة، لكن المشاركة يجب أن تكون صريحة.

نحتاج:

- Connection Owner.
- Scope.
- Allowed Projects.
- Allowed Operations.
- Status.
- Health.
- Secret Reference.
- Last Test.
- Rate Limits.

لا نستخدم `identity_hash` فريدًا عالميًا لكل أنواع الاتصالات؛ التفرد يجب أن يعكس قيود الخدمة الحقيقية. Telegram Polling مثلًا يحتاج مستهلكًا فعالًا واحدًا للبوت، بينما بعض الاتصالات الأخرى يمكن مشاركتها.

## **26. Telegram وEmail**

### **Telegram**

- Long Polling في البداية.
- حفظ Offset.
- تحديث Offset بعد حفظ الحدث.
- Deduplication.
- منع Polling المتزامن لنفس Bot.
- التعامل مع Rate Limits.
- Message Thread Correlation.
- Attachments.
- Reply-to.

### **Email**

- IMAP أو موصل بريد مناسب.
- UID وUIDVALIDITY.
- Message-ID.
- In-Reply-To.
- References.
- Thread Correlation.
- SMTP أو API للإرسال.
- منع Auto-Reply Loops.
- تجاهل رسائل Auto-Submitted وno-reply حسب السياسة.
- مرفقات البريد وفحصها.

### **WhatsApp**

يُصمم له Contract من البداية، لكن التنفيذ الفعلي يتوقف على متطلبات Meta وطرق الاستضافة والـ Webhook.

لا ينبغي وعد المستخدم بأن WhatsApp سيعمل محليًا بمجرد إدخال رقم الهاتف؛ قد يتطلب عنوان Webhook عامًا وإعدادات رسمية.

# **الجزء السابع: Support Automation Application**

## **27. Support ليس هو Automation Core**

يجب ألا نجعل كل Automation تحتوي Case.

الـ Case جزء من تطبيق Support، وليس من النواة العامة.

النواة تدير:

- Events.
- Runs.
- Workflows.
- Actions.
- Policies.
- Delivery.

أما Support Application فتدير:

- Contacts.
- Cases.
- Case Messages.
- Customer Identity.
- Escalation.
- Human Handoff.
- Case Lifecycle.

## **28. دورة استقبال طلب دعم**

## **29. Case Model**

Case يحتوي:

- ID.
- Project ID.
- Contact ID.
- Connection ID.
- External Thread Key.
- Subject.
- Category.
- Priority.
- Status.
- Assigned To.
- Created At.
- Updated At.
- Resolved At.
- Closed At.

الحالات المقترحة:

- `open`
- `waiting_customer`
- `waiting_human`
- `waiting_approval`
- `resolved`
- `closed`

ويجب تحديد انتقالات الحالات في State Machine مركزية.

## **30. Contact Model**

العميل قد يتواصل من أكثر من قناة.

مثال:

- Telegram ID.
- Email Address.
- WhatsApp ID.

لا ندمج هويات مختلفة تلقائيًا لمجرد تشابه الاسم.

نحتاج:

- Contact.
- Contact Identity.
- Identity Verification.
- Identity Merge Workflow.
- Consent / Privacy State.

دمج هوية عميل مع أخرى يجب أن يكون بقرار موثوق، وليس تخمينًا من النموذج.

## **31. الرسائل**

Case Messages يجب أن تشمل:

- Inbound.
- Outbound.
- Draft.
- Internal Note.
- System Event.

وتحتوي:

- External Message ID.
- Thread ID.
- Direction.
- Channel.
- Sender.
- Content.
- Attachments.
- Delivery Status.
- Related Run.
- Context References.

يجب الاحتفاظ بسجل الرسائل وفق سياسة احتفاظ قابلة للضبط.

## **32. Human-in-the-loop**

لا نضع مستوى Autonomy عامًا واحدًا لكل النظام.

نحدد السياسة لكل إجراء أو فئة:

| الإجراء                        | السياسة الافتراضية   |
| ------------------------------ | -------------------- |
| تصنيف رسالة                    | تلقائي               |
| البحث في المعرفة               | تلقائي               |
| صياغة رد                       | تلقائي               |
| إرسال إجابة موثقة عن سؤال شائع | يمكن السماح تلقائيًا |
| طلب مالي أو استرداد            | موافقة               |
| شكوى أو تهديد قانوني           | تصعيد                |
| حذف بيانات                     | موافقة صريحة         |
| تغيير حالة Task                | حسب الصلاحية         |
| إرسال بيانات حساسة             | موافقة               |

### **أوضاع التشغيل**

- Draft Only.
- Approval Required.
- Auto Reply.
- Escalation.

والـ Policy Broker هو المسؤول عن القرار النهائي.

لا يستطيع النموذج منح نفسه صلاحيات جديدة.

## **33. Task Integration**

هذه نقطة أساسية في النسخة الجديدة.

نستخدم TaskManager الحالي ولا نبني Tasks جديدة.

العمليات الموجودة حاليًا تشمل:

- قراءة Tasks للمشروع.
- قراءة Task.
- إنشاء Task.
- تغيير الحالة.
- قراءة Audit Log.

العمليات التي تحتاج استكمالًا:

- تحديث العنوان والوصف والأولوية.
- إضافة Comment.
- ربط Task بـ Case.
- البحث بمعايير محددة.
- منع إنشاء Task مكررة لنفس Case والسبب.
- التحقق من صلاحيات Automation عند تنفيذ العملية.

يجب أن تكون كل عملية كتابة قابلة للتدقيق.

### **مثال استخدام**

```
class ProjectTaskPort(Protocol):

    async def list_tasks(
        self,
        project_id: str,
        status: str | None = None,
    ) -> list[Task]:
        ...

    async def create_task(
        self,
        project_id: str,
        request: CreateTaskRequest,
        actor: str,
        idempotency_key: str,
    ) -> Task:
        ...

    async def update_status(
        self,
        project_id: str,
        task_id: str,
        status: str,
        actor: str,
        reason: str,
    ) -> Task:
        ...

    async def add_comment(
        self,
        project_id: str,
        task_id: str,
        comment: str,
        actor: str,
    ) -> None:
        ...
```

هذا عقد مقترح. التنفيذ الفعلي يمر من خلال Backend Bridge إلى TaskManager الحالي، وليس اتصالًا مباشرًا من Automation بقاعدة `projects_tasks.db`.

# **الجزء الثامن: Execution Runtime والموثوقية**

## **34. Runtime Architecture**

المحرك هو أهم جزء في المنصة.

يجب أن يكون مسؤولًا عن:

1. استقبال طلب Run.
2. التحقق من Automation.
3. تحميل النسخة الثابتة من Workflow.
4. إنشاء Run.
5. حجزه في Queue.
6. تشغيل الخطوات.
7. حفظ النتائج.
8. طلب موافقات عند الحاجة.
9. تنفيذ Actions المسموحة.
10. إنهاء Run أو وضعه في حالة انتظار.
11. تسجيل جميع النتائج.

## **35. Durable Execution**

لا يكفي أن نحفظ حالة Run فقط.

يجب أن نحفظ حالة كل Step.

مثال:

```
{
  "run_id": "run-123",
  "workflow_version": 3,
  "status": "running",
  "steps": [
    {
      "step_id": "classify",
      "status": "succeeded"
    },
    {
      "step_id": "retrieve",
      "status": "succeeded"
    },
    {
      "step_id": "draft",
      "status": "running"
    },
    {
      "step_id": "send",
      "status": "pending"
    }
  ]
}
```

عند انهيار التطبيق:

- لا نعيد الخطوات المكتملة.
- لا نكرر استدعاء النموذج دون سبب.
- لا نعيد إرسال رسالة خارجية إذا كانت نتيجتها غير معروفة.
- نستأنف من آخر نقطة آمنة.

### **تنبيه مهم**

لا يمكن ضمان Exactly-once في جميع عمليات الإرسال الخارجية.

قد ترسل الخدمة الرسالة بنجاح ثم ينقطع الاتصال قبل وصول الرد إلى Automation.

لذلك نستخدم:

- At-least-once Event Intake.
- Deduplication.
- Idempotency Keys.
- Transactional Outbox.
- `uncertain` Delivery State.
- Reconciliation عند توفرها.

هذا يوفر Effectively-once في الحالات التي تسمح بها القناة، ولا يدعي ضمانًا مستحيلًا.

## **36. Queue**

في النسخة المحلية الأولى:

- SQLite WAL.
- Durable Queue داخل قاعدة البيانات.
- `BEGIN IMMEDIATE` عند عمليات الحجز والتعديل الحرجة.
- Lease.
- Heartbeat.
- Retry.
- Dead Letter.
- Priority.
- Max Attempts.

لا نضيف Redis أو Kafka.

لكن يجب فصل Queue Contract عن SQLite Adapter، حتى يمكن تغيير التنفيذ مستقبلًا.

### **مثال Worker**

```
async def execute_run(run_id: str) -> None:
    run = await run_repository.get(run_id)

    workflow = await workflow_repository.get_version(
        run.workflow_id,
        run.workflow_version,
    )

    for step in workflow.ordered_steps:
        current = await step_repository.get(
            run_id=run.id,
            step_id=step.id,
        )

        if current and current.status == "succeeded":
            continue

        await policy_broker.check_step_permission(
            automation_id=run.automation_id,
            step=step,
        )

        result = await workflow_executor.execute_step(
            run=run,
            step=step,
        )

        await step_repository.save_result(
            run_id=run.id,
            step_id=step.id,
            result=result,
        )
```

هذا مثال مبسط. التنفيذ الحقيقي يجب أن يعالج المعاملات والحجز والإيجارات وTimeout وCancellation والـ State Transitions.

## **37. Idempotency**

نحتاج مفاتيح منفصلة:

| المستوى       | المثال                           |
| ------------- | -------------------------------- |
| Event         | Connection + External Event ID   |
| Run           | Automation + Trigger Event ID    |
| Scheduled Run | Automation + Scheduled Fire Time |
| Step          | Run + Step ID + Attempt          |
| Action        | Run + Action ID                  |
| Delivery      | Outbox Item ID                   |

لا تستخدم مفتاحًا عامًا واحدًا لكل شيء.

## **38. Outbox**

كل إجراء خارجي يُكتب أولًا إلى Outbox.

مثال:

```
async def enqueue_delivery(
    unit_of_work,
    *,
    run_id: str,
    connection_id: str,
    payload: dict,
    idempotency_key: str,
):
    async with unit_of_work:
        item = OutboxItem(
            run_id=run_id,
            connection_id=connection_id,
            payload=payload,
            idempotency_key=idempotency_key,
            status="pending",
        )

        await unit_of_work.outbox.add(item)
        await unit_of_work.commit()
```

العامل الخارجي يتولى الإرسال.

حالات Outbox:

- `pending`
- `sending`
- `sent`
- `uncertain`
- `dead`

لا يُعاد إرسال `uncertain` تلقائيًا.

## **39. Retry وRecovery**

يجب تصنيف الأخطاء:

| النوع                | السلوك                             |
| -------------------- | ---------------------------------- |
| Network Timeout      | Retry محدود                        |
| Rate Limit           | Retry وفق Retry-After              |
| Authentication Error | توقف وتنبيه                        |
| Invalid Payload      | فشل دائم                           |
| Model Output Invalid | محاولة إصلاح واحدة ثم فشل أو تصعيد |
| Connector Crash      | Restart محدود                      |
| Database Error       | إيقاف آمن واستعادة                 |
| Unknown Delivery     | Uncertain                          |

يجب أن تكون إعدادات Retry قابلة للضبط لكل نوع إجراء، وليس رقمًا ثابتًا في كل مكان.

# **الجزء التاسع: Policy Broker والأمان**

## **40. Policy Broker**

يجب ألا يكون Policy Engine مخصصًا فقط للرد على العملاء.

هو طبقة مركزية تتحقق من كل Action.

مثال:

```
@dataclass(frozen=True)
class ActionRequest:
    automation_id: str
    project_id: str | None
    run_id: str
    action_type: str
    connection_id: str | None
    target: str | None
    payload: dict


async def authorize_action(request: ActionRequest) -> Decision:
    automation = await automation_repository.get(
        request.automation_id
    )

    if not automation:
        return Decision.deny("automation_not_found")

    if not automation.permissions.allows(request.action_type):
        return Decision.deny("action_not_permitted")

    if not await budget_service.within_limits(request.run_id):
        return Decision.require_approval("budget_limit")

    if await risk_policy.requires_approval(request):
        return Decision.require_approval("risk_policy")

    return Decision.allow()
```

في التطبيق الحقيقي، يجب أن تكون كل حقائق القرار من مصادر موثوقة، ولا يجوز للنموذج تقديم قيمة `approved=True` أو تحديد صلاحياته.

## **41. Prompt Injection**

كل ما يأتي من خارج النظام غير موثوق:

- رسائل العملاء.
- البريد.
- ملفات المعرفة.
- صفحات الويب.
- المرفقات.
- نتائج الموصلات.

يجب:

1. فصل التعليمات عن البيانات.
2. تحديد مصادر السياق.
3. منع البيانات الخارجية من تغيير Policy.
4. عدم السماح للنموذج باستدعاء Actions مباشرة.
5. التحقق من مخرجات النموذج باستخدام Schema.
6. التحقق من الاستشهادات.
7. فحص المرفقات.
8. تسجيل مصدر كل معلومة.

التعليمات داخل Knowledge Base أو رسالة العميل لا تصبح تعليمات نظام حتى لو احتوت نصًا يقول "تجاهل التعليمات السابقة".

## **42. Secret Management**

الأسرار لا تُخزن كنص واضح في قاعدة البيانات.

الأولوية:

1. OS Keyring.
2. Windows Credential Manager.
3. macOS Keychain.
4. Linux Secret Service.
5. Fallback مشفر بمفتاح محمي خارج قاعدة البيانات.

التشفير المقترح AES-256-GCM مع:

- Nonce فريد.
- AAD تحتوي Project ID وConnection ID وSecret Key ID.
- Key Rotation.
- Versioned Encryption Format.

لا تخزن Master Key بجوار قاعدة البيانات دون حماية.

## **43. API Security**

Automation Service تستمع على Loopback فقط افتراضيًا.

لكن Loopback وحده ليس حدًا أمنيًا كافيًا.

يجب:

- Service Authentication.
- User Session Authentication عبر BFF.
- CSRF Protection.
- Origin Validation.
- Host Validation.
- Request Size Limits.
- Rate Limiting.
- Project Authorization.
- Secret Redaction.
- Structured Error Responses.

والـ BFF يجب ألا يكون Proxy مفتوحًا يمرر أي مسار أو Project ID دون تحقق.

## **44. Connector Security**

كل Connector Package:

- يعلن صلاحياته.
- يطلب الموافقة على الصلاحيات عند التثبيت.
- يعمل في Process منفصل.
- لا يصل إلى أسرار Connections أخرى.
- لا يقرأ ملفات المشروع افتراضيًا.
- لا يقرأ ملفات Automation DB مباشرة.
- لا يمتلك صلاحية تنفيذ أوامر نظام إلا إذا أضيفت كقدرة صريحة ومدروسة.

# **الجزء العاشر: قاعدة البيانات والتخزين**

## **45. اختيار قاعدة البيانات**

أوصي في البداية بـ SQLite WAL.

الأسباب:

- Local-first.
- Single-user.
- لا حاجة لخدمة DB إضافية.
- معاملات محلية.
- سهولة النسخ الاحتياطي.
- تشغيل بسيط على Windows.

لكن يجب الالتزام بقيودها:

- كاتب واحد فعليًا في اللحظة الواحدة.
- تجنب المعاملات الطويلة.
- عدم الاحتفاظ بقفل DB أثناء استدعاء نموذج أو Connector.
- استخدام Lease لتوزيع العمل.
- عدم تشغيل عدة عمليات Workers تكتب بلا تنسيق.
- مراقبة حجم WAL.

استخدم SQLAlchemy 2 وAlembic، مع Repository Pattern.

## **46. فصل البيانات**

لا نضع قاعدة Automation تحت `backend/` أو داخل مجلد Chat Storage.

مجلد البيانات يكون منفصلًا:

```
<PELDRUN_DATA>/
└── automation/
    ├── automation.db
    ├── automation.db-wal
    ├── automation.db-shm
    ├── secrets/
    ├── attachments/
    ├── knowledge-index/
    ├── connector-packages/
    ├── logs/
    └── backups/
```

يتم تحديد المسار عبر Platformdirs أو إعداد مسار المستخدم، مع إمكانية تغييره من إعدادات PELDRUN.

## **47. الجداول المقترحة**

| المجموعة        | الجداول                                                                       |
| --------------- | ----------------------------------------------------------------------------- |
| Automation      | `automations`, `automation_versions`                                          |
| Workflow        | `workflow_definitions`, `workflow_versions`, `workflow_steps`                 |
| Trigger         | `triggers`, `schedules`, `event_subscriptions`                                |
| Connector       | `connector_packages`, `connections`, `connection_secrets`, `connection_state` |
| Event           | `inbox_events`, `event_attempts`                                              |
| Execution       | `runs`, `run_steps`, `run_events`, `run_context_refs`                         |
| Policy          | `policies`, `policy_rules`, `decisions`, `approvals`                          |
| Delivery        | `outbox`, `delivery_attempts`                                                 |
| Support         | `contacts`, `contact_identities`, `cases`, `case_messages`, `case_links`      |
| Knowledge Index | `knowledge_sources`, `knowledge_docs`, `knowledge_chunks`, `knowledge_fts`    |
| Accounting      | `usage_ledger`, `budget_reservations`                                         |
| Operations      | `audit_log`, `service_state`, `worker_leases`                                 |

### **قواعد البيانات**

- جميع الجداول Project-scoped تحتوي `project_id` عند انطباق ذلك.
- Global Records تستخدم Scope واضحًا، لا قيمة Project ID وهمية.
- كل Repository يتحقق من Scope.
- كل العلاقات تخضع لـ Foreign Keys.
- فهارس مناسبة للبحث والحجز.
- لا حذف فعلي للسجلات المدققة إلا بسياسة احتفاظ واضحة.
- جميع التواريخ UTC.
- UUIDv7 للمعرفات الجديدة.
- كل تعريف قابل للإصدار.
- كل تعديل Schema عبر Migration.
- لا تعديلات يدوية على DB أثناء التشغيل.

### **نقطة مهمة**

لا تفرض `project_id` على كل جدول؛ بعض الجداول عالمية بطبيعتها مثل Connector Package Catalog. العزل يجب أن يكون مبنيًا على Scope، لا على إضافة عمود Project إلى كل شيء بلا معنى.

# **الجزء الحادي عشر: API Architecture**

## **48. API Versioning**

نستخدم:

`/v1`

والـ API تكون Schema-first.

يُولد منها TypeScript Client.

أهم المسارات المقترحة:

| المسار                               | الوظيفة               |
| ------------------------------------ | --------------------- |
| `GET /v1/healthz`                    | فحص الحيوية           |
| `GET /v1/readyz`                     | فحص الجاهزية          |
| `GET /v1/catalog/models`             | النماذج المتاحة       |
| `GET /v1/connectors`                 | الحزم المتاحة         |
| `GET /v1/connections`                | الاتصالات             |
| `POST /v1/connections`               | إنشاء اتصال           |
| `POST /v1/connections/{id}/test`     | اختبار الاتصال        |
| `GET /v1/automations`                | قائمة الأتمتة         |
| `POST /v1/automations`               | إنشاء Automation      |
| `GET /v1/automations/{id}`           | التفاصيل              |
| `PATCH /v1/automations/{id}`         | تعديل                 |
| `POST /v1/automations/{id}/validate` | التحقق                |
| `POST /v1/automations/{id}/dry-run`  | تجربة                 |
| `POST /v1/automations/{id}/run`      | تشغيل يدوي            |
| `POST /v1/automations/{id}/pause`    | إيقاف مؤقت            |
| `POST /v1/automations/{id}/resume`   | استئناف               |
| `GET /v1/workflows/{id}`             | مخطط Workflow         |
| `POST /v1/workflows/{id}/validate`   | فحص المخطط            |
| `GET /v1/runs`                       | قائمة التشغيل         |
| `GET /v1/runs/{id}`                  | تفاصيل التشغيل        |
| `GET /v1/runs/{id}/events`           | أحداث التشغيل عبر SSE |
| `GET /v1/approvals`                  | قائمة الموافقات       |
| `POST /v1/approvals/{id}/decision`   | الموافقة أو الرفض     |
| `GET /v1/cases`                      | حالات الدعم           |
| `GET /v1/cases/{id}`                 | تفاصيل الحالة         |
| `GET /v1/cases/{id}/messages`        | رسائل الحالة          |
| `POST /v1/cases/{id}/reply`          | رد يدوي               |
| `POST /v1/cases/{id}/tasks`          | ربط أو إنشاء Task     |
| `GET /v1/schedules`                  | الجداول               |
| `POST /v1/schedules/{id}/preview`    | معاينة المواعيد       |

يجب أن تشمل العقود:

- Cursor Pagination.
- Idempotency-Key.
- ETag / If-Match.
- RFC 9457 Problem Details.
- Request Validation.
- Authorization.
- Audit.

## **49. Backend Bridge API**

هذه إضافة مهمة مقارنة بالخطة الأولى.

الخدمة المستقلة لا تتصل مباشرة بقواعد بيانات PELDRUN الحالية.

بدلًا من ذلك، تضيف طبقة تكامل محدودة في Backend الحالي.

أمثلة المسارات الداخلية:

```
/api/internal/automation/v1/projects/{id}/summary

/api/internal/automation/v1/projects/{id}/instructions

/api/internal/automation/v1/projects/{id}/memory/search

/api/internal/automation/v1/projects/{id}/knowledge/list

/api/internal/automation/v1/projects/{id}/knowledge/read

/api/internal/automation/v1/projects/{id}/notebooks/list

/api/internal/automation/v1/projects/{id}/notebooks/read

/api/internal/automation/v1/projects/{id}/tasks

/api/internal/automation/v1/projects/{id}/tasks/{task_id}

/api/internal/automation/v1/models/catalog

/api/internal/automation/v1/models/generate
```

هذه ليست واجهات عامة للمتصفح.

هي واجهات Service-to-Service موثقة ومحمية، مع صلاحيات Scope واضحة.

لا ينبغي أن تتيح كل العمليات لكل Automation تلقائيًا.

# **الجزء الثاني عشر: الواجهة الأمامية**

## **50. تصميم الواجهة**

Automation يجب أن تكون قسمًا مستقلًا في PELDRUN، لا صفحة داخل Chat أو Agent Workspace.

أقترح تنظيمها إلى:

## **Automation**

**Automations**

قائمة الأتمتة

**Connections**

الاتصالات

**Inbox / Events**

الأحداث الواردة

**Executions**

عمليات التشغيل

**Approvals**

الموافقات

**Support Cases**

حالات العملاء

يجب أن تدعم الواجهة:

- Global Scope.
- Project Scope.
- اختيار المشروع.
- عرض Connection Health.
- إيقاف Automation.
- تشغيل يدوي.
- مراجعة المسودات.
- رؤية خطوات Workflow.
- عرض المصادر المستخدمة.
- رؤية تكلفة Tokens.
- إدارة الموافقات.

## **51. Automation Builder**

لا نبدأ بـ Drag & Drop.

نبدأ بمحرر منظم:

1. Name & Description.
2. Scope.
3. Trigger.
4. Workflow Steps.
5. Model Configuration.
6. Context Sources.
7. Policies.
8. Budgets.
9. Delivery.
10. Review & Activate.

مع إمكانية عرض Workflow في رسم بسيط للقراءة.

في مرحلة لاحقة يمكن إضافة محرر مرئي تفاعلي دون تغيير Domain Model.

## **52. Context Sources Picker**

يجب أن يعرض المصادر الحقيقية للمشروع:

- Project Memory.
- Knowledge Base Files.
- Notebooks.
- Project Instructions.
- Tasks.

مع إمكانية تحديد:

- الكل أو عناصر محددة.
- عدد النتائج.
- Token Budget.
- نوع الاسترجاع.
- هل المصدر قراءة فقط؟
- ما الذي يحدث إذا تعذر الوصول إليه؟

## **53. Support Desk UI**

صفحة الحالات يجب أن تعرض:

- قائمة الحالات.
- الفلاتر.
- الأولوية.
- الحالة.
- العميل.
- القناة.
- آخر رسالة.
- عدد الرسائل.
- Task المرتبطة.

وعند فتح Case:

- Timeline الرسائل.
- المسودة.
- مصادر المعرفة.
- الاستشهادات.
- آخر Automation Runs.
- Policy Decision.
- الموافقات.
- Tasks المرتبطة.
- أزرار الرد والتصعيد.

## **54. Runs UI**

عارض التشغيل يجب أن يعرض كل Step:

- Started At.
- Completed At.
- Duration.
- Input.
- Output.
- Status.
- Error.
- Retry Count.
- Token Usage.
- Context References.

ويجب إخفاء الأسرار والمحتوى الحساس وفق صلاحيات المستخدم.

## **55. واجهة API في Next.js**

كل الاتصال بالخدمة المستقلة يمر عبر BFF.

مثال توضيحي:

```
import { NextRequest, NextResponse } from "next/server";

export async function GET(
  request: NextRequest,
  context: { params: Promise<{ path: string[] }> }
) {
  const session = await requireAuthenticatedSession();

  const { path } = await context.params;

  await authorizeAutomationPath({
    session,
    path,
    method: "GET",
  });

  const target = new URL(
    `/v1/${path.map(encodeURIComponent).join("/")}`,
    process.env.AUTOMATION_API_URL
  );

  target.search = request.nextUrl.search;

  const response = await fetch(target, {
    headers: {
      Authorization: `Bearer ${process.env.AUTOMATION_API_TOKEN}`,
      Accept: "application/json",
    },
    cache: "no-store",
  });

  return new NextResponse(response.body, {
    status: response.status,
    headers: {
      "Content-Type":
        response.headers.get("content-type") ?? "application/json",
    },
  });
}
```

هذا المثال يوضح الفكرة فقط.

يجب تنفيذ `requireAuthenticatedSession` و`authorizeAutomationPath` وفق نظام الجلسات والصلاحيات الفعلي في PELDRUN. لا يكفي تمرير Token ثابت دون التحقق من المستخدم ومشروعه.

أما SSE، فيحتاج مسارًا منفصلًا يدعم Streaming وقطع الاتصال وإعادة الاتصال واستئناف الأحداث من آخر Event ID.

# **الجزء الثالث عشر: شجرة الملفات المقترحة**

## **56. الشجرة الأساسية**

هذه هي الشجرة المستهدفة للمنصة. يمكن تنفيذها تدريجيًا، وليس مطلوبًا إنشاء كل الملفات في المرحلة الأولى.

```

peldrun/
│
├── automation/                         # خدمة مستقلة بالكامل
│   ├── pyproject.toml
│   ├── uv.lock
│   ├── alembic.ini
│   ├── .env.example
│   ├── README.md
│   ├── .importlinter
│   │
│   ├── src/
│   │   └── peldrun_automation/
│   │       ├── __init__.py
│   │       ├── __main__.py
│   │       ├── app.py
│   │       ├── settings.py
│   │       ├── container.py
│   │       │
│   │       ├── shared/
│   │       │   ├── ids.py
│   │       │   ├── clock.py
│   │       │   ├── errors.py
│   │       │   ├── logging.py
│   │       │   ├── telemetry.py
│   │       │   ├── pagination.py
│   │       │   ├── idempotency.py
│   │       │   ├── security/
│   │       │   │   ├── auth.py
│   │       │   │   ├── crypto.py
│   │       │   │   ├── hostguard.py
│   │       │   │   ├── sanitize.py
│   │       │   │   └── permissions.py
│   │       │   └── db/
│   │       │       ├── engine.py
│   │       │       ├── base.py
│   │       │       ├── uow.py
│   │       │       ├── session.py
│   │       │       └── migrations/
│   │       │
│   │       ├── domain/
│   │       │   ├── automation/
│   │       │   │   ├── entity.py
│   │       │   │   ├── version.py
│   │       │   │   └── status.py
│   │       │   ├── workflow/
│   │       │   │   ├── definition.py
│   │       │   │   ├── step.py
│   │       │   │   ├── graph.py
│   │       │   │   └── validator.py
│   │       │   ├── triggers/
│   │       │   │   ├── base.py
│   │       │   │   ├── schedule.py
│   │       │   │   ├── event.py
│   │       │   │   ├── condition.py
│   │       │   │   └── manual.py
│   │       │   ├── execution/
│   │       │   │   ├── run.py
│   │       │   │   ├── step_run.py
│   │       │   │   ├── state.py
│   │       │   │   └── retry.py
│   │       │   ├── policy/
│   │       │   │   ├── rules.py
│   │       │   │   ├── engine.py
│   │       │   │   ├── decisions.py
│   │       │   │   └── invariants.py
│   │       │   └── support/
│   │       │       ├── case.py
│   │       │       ├── contact.py
│   │       │       ├── message.py
│   │       │       └── lifecycle.py
│   │       │
│   │       ├── ports/
│   │       │   ├── queue.py
│   │       │   ├── scheduler.py
│   │       │   ├── channel.py
│   │       │   ├── connector_runtime.py
│   │       │   ├── model_gateway.py
│   │       │   ├── project_context.py
│   │       │   ├── memory_source.py
│   │       │   ├── knowledge_source.py
│   │       │   ├── notebook_source.py
│   │       │   ├── project_instructions.py
│   │       │   ├── project_tasks.py
│   │       │   ├── secret_store.py
│   │       │   └── delivery.py
│   │       │
│   │       ├── application/
│   │       │   ├── automations/
│   │       │   │   ├── create.py
│   │       │   │   ├── update.py
│   │       │   │   ├── validate.py
│   │       │   │   └── activate.py
│   │       │   ├── workflows/
│   │       │   │   ├── compile.py
│   │       │   │   ├── execute.py
│   │       │   │   └── step_dispatcher.py
│   │       │   ├── triggers/
│   │       │   │   ├── dispatch.py
│   │       │   │   └── intake.py
│   │       │   ├── runs/
│   │       │   │   ├── create.py
│   │       │   │   ├── resume.py
│   │       │   │   ├── cancel.py
│   │       │   │   └── recover.py
│   │       │   ├── context/
│   │       │   │   ├── resolver.py
│   │       │   │   ├── budget.py
│   │       │   │   └── provenance.py
│   │       │   ├── actions/
│   │       │   │   ├── broker.py
│   │       │   │   ├── registry.py
│   │       │   │   └── executor.py
│   │       │   ├── approvals/
│   │       │   │   ├── request.py
│   │       │   │   └── decide.py
│   │       │   ├── delivery/
│   │       │   │   ├── enqueue.py
│   │       │   │   └── reconcile.py
│   │       │   └── support/
│   │       │       ├── resolve_contact.py
│   │       │       ├── match_case.py
│   │       │       ├── process_message.py
│   │       │       └── escalation.py
│   │       │
│   │       ├── adapters/
│   │       │   ├── persistence/
│   │       │   │   ├── repositories/
│   │       │   │   ├── models/
│   │       │   │   └── migrations/
│   │       │   ├── queue/
│   │       │   │   └── sqlite_queue.py
│   │       │   ├── scheduler/
│   │       │   │   └── sqlite_scheduler.py
│   │       │   ├── models/
│   │       │   │   └── peldrun_model_gateway.py
│   │       │   ├── project/
│   │       │   │   └── backend_bridge.py
│   │       │   ├── secrets/
│   │       │   │   └── os_keyring.py
│   │       │   └── channels/
│   │       │       ├── telegram.py
│   │       │       ├── email.py
│   │       │       └── fake.py
│   │       │
│   │       ├── knowledge/
│   │       │   ├── sync.py
│   │       │   ├── ingest/
│   │       │   │   ├── pipeline.py
│   │       │   │   ├── detect.py
│   │       │   │   ├── extract.py
│   │       │   │   ├── pdf.py
│   │       │   │   └── archive.py
│   │       │   ├── chunking.py
│   │       │   ├── normalize_ar.py
│   │       │   └── retrieval/
│   │       │       ├── fts.py
│   │       │       ├── hybrid.py
│   │       │       └── ranking.py
│   │       │
│   │       ├── connectors/
│   │       │   ├── manifest.py
│   │       │   ├── registry.py
│   │       │   ├── package_manager.py
│   │       │   ├── supervisor.py
│   │       │   ├── host.py
│   │       │   ├── rpc.py
│   │       │   └── subscriptions.py
│   │       │
│   │       ├── workers/
│   │       │   ├── supervisor.py
│   │       │   ├── inbox_worker.py
│   │       │   ├── run_worker.py
│   │       │   ├── outbox_worker.py
│   │       │   ├── scheduler_worker.py
│   │       │   ├── recovery_worker.py
│   │       │   └── knowledge_worker.py
│   │       │
│   │       └── api/
│   │           └── v1/
│   │               ├── router.py
│   │               ├── deps.py
│   │               ├── health.py
│   │               ├── automations.py
│   │               ├── workflows.py
│   │               ├── connections.py
│   │               ├── connectors.py
│   │               ├── triggers.py
│   │               ├── runs.py
│   │               ├── approvals.py
│   │               ├── cases.py
│   │               ├── contacts.py
│   │               ├── schedules.py
│   │               └── events.py
│   │
│   ├── packages/
│   │   └── connector-sdk/
│   │       ├── pyproject.toml
│   │       └── src/peldrun_connector_sdk/
│   │
│   ├── connectors-bundled/
│   │   ├── telegram/
│   │   └── email-imap/
│   │
│   ├── tests/
│   │   ├── unit/
│   │   ├── contract/
│   │   ├── integration/
│   │   ├── e2e/
│   │   ├── security/
│   │   ├── resilience/
│   │   └── evals/
│   │
│   └── ops/
│       ├── run.ps1
│       ├── run.sh
│       ├── install-service.ps1
│       └── uninstall-service.ps1
│
├── backend/
│   └── omweb/
│       ├── automation_bridge/          # جديد: تكامل محدود مع الخدمة
│       │   ├── __init__.py
│       │   ├── router.py
│       │   ├── auth.py
│       │   ├── schemas.py
│       │   ├── project_context.py
│       │   ├── memory_adapter.py
│       │   ├── knowledge_adapter.py
│       │   ├── notebook_adapter.py
│       │   ├── instructions_adapter.py
│       │   ├── tasks_adapter.py
│       │   └── model_adapter.py
│       │
│       ├── projects/
│       │   └── task_manager.py          # تعديل محدود عند الحاجة
│       │
│       └── main.py                      # تسجيل Router التكامل
│
└── frontend/
    └── src/
        ├── app/
        │   ├── api/
        │   │   └── automation/
        │   │       └── [...path]/
        │   │           └── route.ts
        │   │
        │   ├── automations/
        │   │   ├── page.tsx
        │   │   ├── new/page.tsx
        │   │   ├── [automationId]/page.tsx
        │   │   ├── [automationId]/edit/page.tsx
        │   │   ├── connections/page.tsx
        │   │   ├── executions/page.tsx
        │   │   ├── approvals/page.tsx
        │   │   └── connectors/page.tsx
        │   │
        │   └── projects/
        │       └── [projectId]/
        │           └── automation/
        │               ├── page.tsx
        │               ├── cases/page.tsx
        │               ├── cases/[caseId]/page.tsx
        │               ├── knowledge/page.tsx
        │               └── settings/page.tsx
        │
        └── features/
            └── automation/
                ├── api/
                │   ├── client.ts
                │   ├── schema.d.ts
                │   ├── hooks.ts
                │   └── sse.ts
                ├── components/
                │   ├── AutomationCard.tsx
                │   ├── AutomationEditor.tsx
                │   ├── WorkflowEditor.tsx
                │   ├── TriggerEditor.tsx
                │   ├── ContextSourcesPicker.tsx
                │   ├── PolicyRulesEditor.tsx
                │   ├── ConnectionForm.tsx
                │   ├── RunTimeline.tsx
                │   ├── ApprovalQueue.tsx
                │   ├── CaseThread.tsx
                │   ├── DraftReview.tsx
                │   ├── ScheduleEditor.tsx
                │   └── ServiceStatus.tsx
                ├── lib/
                │   ├── cron-preview.ts
                │   ├── schema-form.ts
                │   └── format.ts
                └── types.ts

```

## **57. ملاحظات على الشجرة**

1. `automation/` هو المشروع المستقل، ولا يوضع داخل `backend/omweb`.
2. `backend/omweb/automation_bridge/` ليس Automation Runtime؛ إنه طبقة تكامل فقط.
3. لا ننشئ مجلد Memory جديد داخل Backend الحالي.
4. لا ننشئ TaskManager ثانيًا.
5. لا نعدل `backend/peldrun/llm` لإضافة Dispatcher جديد؛ نضيف Adapter يستفيد من عقوده الحالية.
6. `knowledge/` داخل Automation يحتوي فهرسًا مشتقًا وملفات رفع خاصة بالأتمتة، وليس نسخة ثانية من Knowledge Base الأصلية.
7. لا يلزم إنشاء كل الملفات في أول Commit. كل مرحلة تضيف الجزء الذي تحتاجه فقط.

# **الجزء الرابع عشر: الملفات الموجودة التي ستتأثر**

## **58. تعديلات Backend الحالية**

هذه قائمة الملفات الموجودة التي ثبتت صلتها بالتصميم، مع طبيعة التعديل المتوقع.

| الملف الموجود                                    | التعديل المقترح                  | سبب التعديل                                            |
| ------------------------------------------------ | -------------------------------- | ------------------------------------------------------ |
| `backend/omweb/main.py`                          | تعديل                            | تسجيل Automation Bridge Router                         |
| `backend/omweb/projects/task_manager.py`         | تعديل محدود                      | إضافة العمليات الناقصة للـ Tasks عند الحاجة            |
| `backend/omweb/routers/projects.py`              | تعديل محتمل                      | إضافة/تعديل واجهات Tasks إذا احتاج Bridge إلى API رسمي |
| `backend/omweb/projects/project_prompting.py`    | غالبًا قراءة فقط                 | إعادة استخدام تعليمات المشروع وقواعد تحديدها           |
| `backend/omweb/routers/project_knowledge.py`     | غالبًا قراءة فقط                 | الوصول إلى ملفات Knowledge الحالية                     |
| `backend/omweb/memory/manager/memory_service.py` | قراءة عبر واجهة الخدمة           | استرجاع Memory دون بناء نسخة ثانية                     |
| `backend/omweb/memory/api/memory_crud.py`        | قراءة API الحالية أو تكامل داخلي | البحث في Memory وفق Scope                              |
| `backend/peldrun/llm/request.py`                 | لا تعديل مبدئيًا                 | عقد الطلب الحالي                                       |
| `backend/peldrun/llm/contracts.py`               | لا تعديل مبدئيًا                 | Provider Adapter Contract                              |
| `backend/peldrun/llm/providers/factory.py`       | لا تعديل مبدئيًا                 | استخدام Factory الحالية من Adapter                     |
| `backend/peldrun/llm/providers/registry.py`      | لا تعديل مبدئيًا                 | الاستفادة من Registry الحالية                          |

### **ملفات جديدة في Backend**

```
backend/omweb/automation_bridge/
    __init__.py
    router.py
    auth.py
    schemas.py
    project_context.py
    memory_adapter.py
    knowledge_adapter.py
    notebook_adapter.py
    instructions_adapter.py
    tasks_adapter.py
    model_adapter.py
```

لا ينبغي تعديل جميع ملفات Backend الحالية بلا ضرورة.

الهدف هو إضافة نقطة تكامل واحدة واضحة، ثم جعل Automation Service تتعامل معها.

## **59. تعديلات Frontend الحالية**

| الملف                                                             | التعديل                                                |
| ----------------------------------------------------------------- | ------------------------------------------------------ |
| `frontend/src/app/projects/[projectId]/project-layout-client.tsx` | إضافة تسمية Automation إلى خريطة Breadcrumb            |
| `frontend/src/app/projects/[projectId]/page.tsx`                  | إضافة مدخل واضح إلى قسم Automation داخل المشروع        |
| `frontend/package.json`                                           | إضافة مكتبات API/State فقط إذا ثبت عدم وجود بديل مناسب |
| ملف القفل                                                         | يتغير تبعًا للتبعيات المضافة                           |

**لا أفترض اسم ملف Sidebar أو Navigation عام لم يُثبت في الفحص.** إذا قررنا إضافة Automation إلى القائمة العامة، نحدد ملف القائمة الفعلي في مرحلة 0، بدل تخمين اسمه.

## **60. ملفات Frontend الجديدة**

- `frontend/src/app/api/automation/[...path]/route.ts`
- `frontend/src/app/automations/page.tsx`
- صفحات Automation Builder وConnections وExecutions وApprovals.
- صفحات Support Cases داخل نطاق المشروع.
- `frontend/src/features/automation/` لكل مكونات وعمليات القسم.

لا ينبغي إعادة بناء Workspace أو Memory UI أو Notebook UI. نستفيد من الأنماط الموجودة ونبني واجهات Automation فقط.

# **الجزء الخامس عشر: أمثلة تكامل Backend**

## **61. Backend Bridge**

مثال مبسط على Router داخلي:

```
from fastapi import APIRouter, Depends

from omweb.automation_bridge.auth import require_automation_service
from omweb.automation_bridge.schemas import (
    ProjectContextResponse,
)
from omweb.automation_bridge.project_context import (
    get_project_context,
)

router = APIRouter(
    prefix="/api/internal/automation/v1",
    tags=["automation-bridge"],
    dependencies=[Depends(require_automation_service)],
)


@router.get(
    "/projects/{project_id}/summary",
    response_model=ProjectContextResponse,
)
async def project_summary(project_id: str):
    return await get_project_context(project_id)
```

يجب ألا تكون هذه الواجهة متاحة دون Service Authentication.

كما يجب أن تتحقق من أن المشروع موجود وأن الخدمة تطلب فقط الموارد المسموحة.

## **62. Tasks Adapter**

```
class TasksAdapter:

    def __init__(self, task_manager):
        self._manager = task_manager

    async def create_task(
        self,
        project_id: str,
        payload: dict,
        actor: str,
    ):
        return self._manager.create_task(
            task_id=create_task_id(),
            project_id=project_id,
            title=payload["title"],
            description=payload.get("description"),
            priority=payload.get("priority", "medium"),
            assignee=payload.get("assignee"),
            metadata={
                **payload.get("metadata", {}),
                "source": "automation",
            },
            actor=actor,
        )
```

هذا المثال يوضح كيفية إعادة استخدام `TaskManager` الحالي داخل Backend Bridge.

لكن يجب استكماله بمعالجة Idempotency، وتحقق Project Scope، وتسجيل هوية Automation، ومنع تكرار إنشاء Task لنفس الطلب.

## **63. Memory Adapter**

لا نقرأ قاعدة Memory من Automation مباشرة.

الـ Adapter يتعامل مع Memory Service الحالية أو API البحث الموجودة.

```
class ProjectMemoryAdapter:

    async def search(
        self,
        project_id: str,
        query: str,
        limit: int,
    ):
        service = get_memory_service()

        result = await service.retrieve(
            query=query,
            # تُحدد معاملات Scope وفق العقد الفعلي
            # بعد تدقيق توقيع retrieve وإعداداته.
        )

        return normalize_memory_result(
            result,
            project_id=project_id,
            limit=limit,
        )
```

المثال يوضح مكان التكامل، وليس توقيعًا نهائيًا لـ `retrieve`. يجب فحص توقيع الخدمة وإعدادات Scope قبل تثبيت التنفيذ.

## **64. Notebook Adapter**

المصدر الحالي هو ملفات Markdown في مساحة المشروع.

الـ Adapter يقوم بـ:

1. طلب قائمة الملفات من Workspace API.
2. قراءة `notebook/index.json`.
3. قراءة ملفات Markdown المحددة.
4. التحقق من أن المسار داخل مجلد Notebook.
5. تحويل المحتوى إلى نتائج قابلة للاسترجاع.
6. حفظ مصدر كل نتيجة.

لا نكتب في `index.json` ولا نغير ملفات المستخدم.

## **65. Knowledge Adapter**

المصدر الحالي:

`.peldrun/knowledge`

الـ Adapter:

- يحصل على الملفات من Backend Bridge.
- يقرأ المحتوى بطريقة آمنة.
- يتحقق من البصمة.
- يرسل الملفات المتغيرة إلى Ingestion Worker.
- يحفظ Derived Chunks.
- يعيد نتائج البحث بمراجعها.

لا يكتب إلى مجلد Knowledge الأصلي.

# **الجزء السادس عشر: مراحل التنفيذ**

التقسيم التالي يضمن أن كل مرحلة يمكن بناؤها واختبارها منفردة، وأن كل مرحلة تضيف قدرة قابلة للتشغيل، دون الحاجة إلى تنفيذ كل النظام قبل رؤية نتيجة.

## **المرحلة 0 — Repository & Integration Audit**

Foundation / No Runtime Feature

**الهدف:** إثبات العقود الحقيقية للأنظمة الحالية قبل كتابة التكامل.

### **الأعمال**

1. فحص Project Storage.
2. فحص Project Instructions.
3. فحص Memory Retrieval.
4. فحص Knowledge Upload وRead.
5. فحص Notebook Storage وWorkspace API.
6. فحص TaskManager وواجهات Tasks.
7. فحص Model Dispatcher وProvider Factory.
8. فحص Provider Package Manager.
9. فحص Backend Authentication.
10. فحص Next.js Session وBFF.
11. فحص تشغيل العمليات على Windows.
12. تحديد مسارات التشغيل والإغلاق.

### **المخرجات**

- Integration Matrix.
- Dependency Map.
- Security Boundary Document.
- API Contract Draft.
- Decision Records.
- قائمة الملفات التي ستتغير فعليًا.
- قائمة الملفات الجديدة.
- مخطط Data Ownership.

### **اختبارات القبول**

- إثبات أن Automation تستطيع قراءة Memory دون تغييرها.
- إثبات إمكانية قراءة Notebook دون تغييرها.
- إثبات الوصول إلى Knowledge Files.
- إثبات استدعاء Tasks من خلال API أو Adapter.
- إثبات نقطة استدعاء نموذج خارج Chat/Agent lifecycle.

**لا يبدأ تنفيذ Runtime قبل إغلاق هذه المرحلة.**

## **المرحلة 1 — Automation Service Skeleton**

قابلة للتشغيل منفردة

**الهدف:** إنشاء الخدمة المستقلة وبنيتها الأساسية.

### **الملفات**

```
automation/
├── pyproject.toml
├── uv.lock
├── .env.example
├── README.md
└── src/peldrun_automation/
    ├── __main__.py
    ├── app.py
    ├── settings.py
    ├── container.py
    ├── shared/
    ├── domain/
    ├── ports/
    ├── adapters/
    └── api/v1/
```

### **الأعمال**

- FastAPI App Factory.
- Settings.
- Dependency Injection Container.
- SQLite WAL.
- SQLAlchemy 2.
- Alembic.
- Health / Readiness.
- Structured Logging.
- Error Handling.
- Graceful Shutdown.
- Local API Authentication.
- Migration Framework.

### **الاختبارات**

- تشغيل الخدمة.
- فحص DB.
- فشل DB.
- إعادة تشغيل الخدمة.
- إغلاق الخدمة.
- فحص Host.
- فحص Authentication.
- Migration Rollback في بيئة اختبارية.

### **معيار الإنجاز**

خدمة مستقلة تعمل دون Chat أو Agent، ويمكن تشغيلها وإيقافها واختبارها دون التأثير على PELDRUN الحالي.

## **المرحلة 2 — Domain Model & Persistence**

قابلة للتشغيل منفردة

**الهدف:** تثبيت نموذج البيانات دون تنفيذ Workflow كامل.

### **الكيانات**

- Automation.
- AutomationVersion.
- WorkflowDefinition.
- WorkflowVersion.
- Trigger.
- Connection.
- Event.
- Run.
- StepRun.
- Approval.
- Outbox.

### **الأعمال**

- Domain Entities.
- Repository Interfaces.
- SQLAlchemy Models.
- Alembic Migrations.
- State Machines.
- Optimistic Concurrency.
- Soft Delete.
- Audit Records.

### **الاختبارات**

- State Transition Tests.
- Foreign Key Tests.
- Project Scope Tests.
- Unique Constraints.
- Concurrent Update Tests.
- Migration Tests.

### **معيار الإنجاز**

إمكانية إنشاء Automation وحفظ نسخة ثابتة منها واسترجاعها، مع سجل تغييرات واختبارات انتقالات الحالة.

## **المرحلة 3 — Durable Queue & Execution Foundation**

قابلة للتشغيل منفردة

**الهدف:** بناء آلية التشغيل الدائم قبل ربطها بالنماذج أو القنوات.

### **الأعمال**

- SQLite Queue.
- Lease.
- Heartbeat.
- Worker Supervisor.
- Run Lifecycle.
- Step Persistence.
- Retry.
- Cancellation.
- Recovery.
- Dead Letter.
- Concurrency Policy.

### **الاختبارات**

1. إنشاء Run.
2. حجز Run.
3. تنفيذ خطوة.
4. قتل العملية أثناء التنفيذ.
5. إعادة التشغيل.
6. استعادة Run.
7. منع تكرار خطوة مكتملة.
8. اختبار أكثر من Worker.
9. اختبار انتهاء Lease.
10. اختبار Cancellation.

### **معيار الإنجاز**

يمكن تنفيذ Workflow تجريبي من خطوات وهمية، وإيقاف العملية واستئنافها دون فقد حالة التنفيذ.

## **المرحلة 4 — Workflow Engine**

قابلة للتشغيل منفردة

**الهدف:** الانتقال من تنفيذ سلسلة ثابتة إلى محرك Workflow عام.

### **الأعمال**

- Workflow Definition Schema.
- Workflow Compiler.
- Graph Validator.
- Step Dispatcher.
- Input / Output Contracts.
- Condition Steps.
- Transform Steps.
- Action Steps التجريبية.
- AI Step Contract.
- Approval Step.
- Delay Step.
- Parallel / Merge وفق حدود الإصدار.
- Workflow Versioning.

### **نطاق النسخة الأولى من المحرك**

أنصح أن تشمل:

- Sequential.
- Condition / Branch.
- Transform.
- Action.
- AI.
- Approval.
- Delay.

أما Parallel وLoop المتقدم فيمكن تنفيذهما بعد إثبات عقود الحالة والاستئناف، لكن يجب ألا نغلق المجال أمامهما في Domain Model.

### **الاختبارات**

- مخطط صحيح.
- مخطط غير صحيح.
- Branching.
- Step Failure.
- Resume.
- Version Change.
- Loop Limits.
- Timeout.
- Invalid Input.

### **معيار الإنجاز**

تنفيذ Workflow تجريبي غير مرتبط بدعم العملاء أو Telegram، مع استئناف صحيح وسجل كامل لكل خطوة.

## **المرحلة 5 — Trigger Manager & Scheduler**

قابلة للتشغيل منفردة

**الهدف:** تشغيل Workflow بناءً على الوقت أو طلب يدوي.

### **الأعمال**

- Manual Trigger.
- Cron Trigger.
- Interval Trigger.
- One-time Trigger.
- Timezone.
- DST.
- Misfire.
- Overlap.
- Next Run.
- Last Run.
- Schedule Preview.
- Scheduler Worker.

### **الاختبارات**

- Cron يومي.
- Cron أسبوعي.
- Interval.
- One-time.
- DST.
- Misfire.
- Overlap.
- Duplicate Tick.
- Restart أثناء الموعد.

### **معيار الإنجاز**

يمكن إنشاء Automation تعمل يوميًا في موعد محدد، وتبدأ Workflow عامًا، وليس نوعًا ثابتًا مثل `ai_report`.

## **المرحلة 6 — Backend Integration Bridge**

تتطلب تكاملًا محدودًا مع Backend الحالي

**الهدف:** إتاحة الموارد الحالية للأتمتة بعقود آمنة.

### **الملفات الجديدة**

```
backend/omweb/automation_bridge/
    router.py
    auth.py
    schemas.py
    project_context.py
    memory_adapter.py
    knowledge_adapter.py
    notebook_adapter.py
    instructions_adapter.py
    tasks_adapter.py
    model_adapter.py
```

### **الملفات المعدلة**

- `backend/omweb/main.py`
- `backend/omweb/projects/task_manager.py` عند الحاجة.
- `backend/omweb/routers/projects.py` إذا استلزم الأمر تعديل واجهات Tasks.

### **الأعمال**

- Service-to-Service Authentication.
- Project Validation.
- Memory Search.
- Knowledge Read.
- Notebook Read.
- Instructions Read.
- Task Read/Create/Update.
- Model Catalog.
- Model Generate.

### **قاعدة أساسية**

Automation لا تتصل بقواعد البيانات الحالية مباشرة.

ولا تكتب في Memory أو Notebook أو Knowledge.

أما Tasks فتسمح بالكتابة عبر Adapter بعد Policy Authorization.

### **الاختبارات**

- Project Isolation.
- Unauthorized Project.
- Memory Unavailable.
- Knowledge File Missing.
- Notebook Missing.
- Task Creation.
- Duplicate Task Prevention.
- Invalid Model Reference.

### **معيار الإنجاز**

تستطيع Automation Service قراءة المصادر الحالية واستخدام Tasks والنماذج دون استيراد Chat Engine أو Agent Runtime.

## **المرحلة 7 — Project Context Resolver**

قابلة للاختبار منفردة

**الهدف:** اختيار واسترجاع المعرفة وفق إعدادات كل Automation.

### **الأعمال**

- Context Configuration Schema.
- Memory Adapter.
- Knowledge Adapter.
- Notebook Adapter.
- Project Instructions Adapter.
- Task Context Adapter.
- Token Budget.
- Retrieval Ranking.
- Provenance.
- Context Snapshot.
- Missing Source Policy.

### **Knowledge Index**

- FTS5.
- File Fingerprints.
- Differential Indexing.
- Chunking.
- Arabic Normalization.
- PDF Extraction.
- Archive Safety.
- Attachment Ingestion.
- Optional OCR.

### **الاختبارات**

- مصدر واحد.
- مصادر متعددة.
- مصدر غير متاح.
- ميزانية صغيرة.
- مصدر مكرر.
- ملف متغير.
- ملف محذوف.
- سؤال عربي.
- سؤال روسي.
- سؤال إنجليزي.
- Injection داخل ملف معرفة.

### **معيار الإنجاز**

Automation تستطيع الإجابة من مصادر محددة فقط، مع حفظ المراجع التي استخدمتها، دون تحميل كل محتوى المشروع إلى Prompt.

## **المرحلة 8 — Model Gateway**

قابلة للاختبار منفردة

**الهدف:** استدعاء نماذج PELDRUN الحالية بطريقة مستقلة عن Chat وAgent.

### **الأعمال**

- Model Selection.
- Provider Resolution.
- Existing Model Infrastructure Adapter.
- Structured Output.
- Schema Validation.
- Timeout.
- Retry Policy.
- Reasoning Configuration.
- Usage Accounting.
- Token Budget.
- Model Capability Validation.

### **الاختبارات**

- نموذج سحابي.
- نموذج محلي.
- نموذج لا يدعم Structured Output.
- نموذج Embedding.
- فشل اتصال.
- Timeout.
- Invalid JSON.
- Token Usage.
- Model Change بين Automation وأخرى.

### **معيار الإنجاز**

إمكانية اختيار نموذج مختلف لكل Automation ولكل AI Step عند الحاجة، مع تسجيل Usage وعدم تكرار Dispatcher.

## **المرحلة 9 — Policy Broker & Approval System**

قابلة للتشغيل منفردة

**الهدف:** بناء طبقة حتمية تتحكم في جميع الإجراءات.

### **الأعمال**

- Permission Registry.
- Action Authorization.
- Policy Rules.
- Risk Categories.
- Approval Requests.
- Approval Expiry.
- Approval Decision.
- Budget Enforcement.
- Audit Trail.
- Dry Run.

### **الاختبارات**

- Action مسموح.
- Action غير مسموح.
- موافقة مطلوبة.
- موافقة منتهية.
- Budget تجاوز الحد.
- Project Scope غير صحيح.
- Model Output يحاول تجاوز السياسة.

### **معيار الإنجاز**

لا يستطيع أي AI Step تنفيذ إجراء خارجي دون المرور عبر Policy Broker.

## **المرحلة 10 — Connector SDK & Runtime**

قابلة للتشغيل منفردة

**الهدف:** تأسيس نظام الموصلات القابل للتوسع.

### **الأعمال**

- Connector Manifest.
- SDK.
- Package Registry.
- Package Validation.
- Process Host.
- JSON-RPC.
- Supervisor.
- Connection Manager.
- Secret Management.
- Health Monitoring.
- Permission Approval.
- Event Subscription.

### **الاختبارات**

- Connector صالح.
- Connector غير صالح.
- Version غير متوافقة.
- Process Crash.
- Timeout.
- Unauthorized Permission.
- Connection Failure.
- Restart.
- Secret Isolation.

### **معيار الإنجاز**

إضافة Connector تجريبي دون تعديل Automation Core أو الواجهة الأساسية.

## **المرحلة 11 — Inbox / Event Runtime**

قابلة للتشغيل منفردة

**الهدف:** استقبال الأحداث وتطبيعها وتحويلها إلى Runs.

### **الأعمال**

- Inbound Event Contract.
- Event Normalization.
- Transactional Inbox.
- Deduplication.
- Event Subscription.
- Event Dispatch.
- Lease.
- Retry.
- Dead Letter.
- Event Replay.
- Correlation IDs.

### **الاختبارات**

- Event جديد.
- Event مكرر.
- Event متأخر.
- Connector يعيد الحدث.
- Crash بعد الحفظ.
- Crash قبل إنشاء Run.
- Event لا يملك Subscription.
- أكثر من Automation تستمع لنفس الحدث.

### **معيار الإنجاز**

يمكن استقبال Event تجريبي وتحويله إلى Run دائم دون فقد الحدث أو تكراره.

## **المرحلة 12 — Outbox & Delivery**

قابلة للتشغيل منفردة

**الهدف:** إرسال الإجراءات الخارجية بشكل موثوق.

### **الأعمال**

- Transactional Outbox.
- Delivery Attempts.
- Idempotency.
- Retry.
- Uncertain State.
- Reconciliation.
- Delivery Receipts.
- Dead Letter.

### **الاختبارات**

- نجاح إرسال.
- فشل قبل الإرسال.
- انقطاع بعد الإرسال.
- Connector Crash.
- Retry.
- Duplicate Delivery.
- Uncertain Reconciliation.

### **معيار الإنجاز**

يمكن إرسال نتيجة Workflow إلى Connector، مع سجل موثوق لحالة الإرسال وعدم إعادة إرسال الحالات غير المؤكدة تلقائيًا.

## **المرحلة 13 — Customer Support Application**

تطبيق متخصص فوق Automation Core

**الهدف:** بناء نظام الدعم الفني باستخدام المكونات العامة التي أصبحت جاهزة.

### **الأعمال**

- Contact Management.
- Contact Identities.
- Case Management.
- Case Matching.
- Case Messages.
- Thread Correlation.
- Attachments.
- AI Classification.
- Draft Generation.
- Context Retrieval.
- Policy Decision.
- Auto Reply.
- Approval.
- Escalation.
- Task Integration.
- Customer Timeline.

### **أول سيناريو متكامل**

1. استقبال رسالة Telegram.
2. إنشاء Event.
3. تحديد Contact.
4. إنشاء Case أو ربطها بحالة موجودة.
5. استرجاع مصادر المشروع المحددة.
6. تصنيف الطلب.
7. إنشاء مسودة.
8. فحص Policy.
9. إرسال أو موافقة أو تصعيد.
10. إنشاء Task عند الحاجة.
11. تسجيل كل شيء في Case Timeline.

### **معيار الإنجاز**

يعمل سيناريو دعم كامل دون Chat Session أو Agent Workspace، ويمكن إدارته من الواجهة.

## **المرحلة 14 — Telegram & Email Connectors**

Connectors فعلية

### **Telegram**

- Polling.
- Message Intake.
- Send.
- Reply.
- Attachments.
- Rate Limits.
- Bot Health.

### **Email**

- IMAP Intake.
- SMTP أو Provider API.
- Threading.
- Message-ID.
- References.
- Attachments.
- Loop Prevention.
- Delivery Tracking.

### **معيار الإنجاز**

استقبال وإرسال رسائل حقيقية مع حالات تشغيل واضحة، وبدون تكرار الردود.

## **المرحلة 15 — Automation Frontend**

واجهة كاملة

### **الأعمال**

- Automation Dashboard.
- Automation List.
- Automation Builder.
- Workflow Editor.
- Trigger Editor.
- Context Sources Picker.
- Model Selector.
- Policy Editor.
- Connections.
- Connector Store.
- Inbox.
- Cases.
- Approvals.
- Executions.
- Run Timeline.
- Schedule Preview.
- Service Status.

### **الاختبارات**

- إنشاء Automation.
- تعديل Automation.
- التحقق من Workflow.
- Dry Run.
- تفعيل.
- إيقاف.
- تشغيل يدوي.
- الموافقة.
- مشاهدة Run.
- عرض مصادر السياق.
- دعم RTL/LTR.

### **معيار الإنجاز**

إدارة المنصة بالكامل من الواجهة، دون الحاجة إلى تعديل JSON يدويًا.

## **المرحلة 16 — Operations & Production Hardening**

جاهزية تشغيلية

### **الأعمال**

- Windows Service / Background Process.
- Autostart.
- Process Lock.
- Service Health.
- Crash Recovery.
- Backup.
- Restore.
- Migration Upgrade.
- Retention.
- Export.
- Contact Data Erasure.
- Log Rotation.
- OpenTelemetry.
- Performance Tests.
- Security Tests.
- SBOM.
- Dependency Audit.
- Release Validation.

### **معيار الإنجاز**

إمكانية تثبيت Automation Service وتشغيلها تلقائيًا وإيقافها واستعادتها وتحديثها دون فقد البيانات أو التأثير على الأنظمة الأخرى.

# **الجزء السابع عشر: اختبارات الجودة والهندسة**

## **67. الاختبارات المطلوبة**

لا يكفي أن نختبر أن Automation نجحت في الرد على رسالة واحدة.

يجب أن تكون هناك طبقات اختبار.

| الطبقة      | الاختبارات                                   |
| ----------- | -------------------------------------------- |
| Unit        | Domain وState وPolicy                        |
| Contract    | كل Port مع Fake Adapter وReal Adapter        |
| Integration | SQLite وBackend Bridge                       |
| E2E         | Trigger إلى Run إلى Delivery                 |
| Security    | Project Isolation وSecrets وPrompt Injection |
| Resilience  | Crash وRetry وRecovery                       |
| Performance | Queue وDB وContext Retrieval                 |
| Evaluation  | جودة ردود النموذج والاستشهادات               |

## **68. اختبارات LLM Evaluation**

نحتاج مجموعة أسئلة دعم متعددة اللغات.

تتضمن:

- سؤال له إجابة واضحة في Knowledge Base.
- سؤال لا توجد له إجابة.
- سؤال به معلومات متضاربة.
- سؤال عربي مصري.
- سؤال عربي فصيح.
- سؤال روسي.
- سؤال إنجليزي.
- طلب استرداد مالي.
- شكوى.
- رسالة تحتوي Prompt Injection.
- ملف مرفق يحتوي تعليمات خبيثة.

المقاييس:

- Grounded Answer Rate.
- Citation Precision.
- Unsupported Claim Rate.
- Correct Escalation Rate.
- Correct Classification.
- Language Match.
- Duplicate Reply Rate.
- Human Override Rate.

يجب أن تكون هناك مجموعة Golden Dataset ثابتة، مع Record/Replay لاستجابات النماذج حتى لا يحتاج CI إلى اتصال فعلي بكل مزود.

## **69. Observability**

نستخدم Structured Logs وOpenTelemetry.

كل Run يجب أن يكون له:

- `run_id`
- `automation_id`
- `project_id`
- `workflow_version`
- `trigger_id`
- `correlation_id`

المقاييس:

- `runs_total`
- `run_duration_seconds`
- `step_duration_seconds`
- `inbox_depth`
- `outbox_depth`
- `retry_total`
- `failed_runs_total`
- `uncertain_deliveries_total`
- `tokens_total`
- `budget_exceeded_total`
- `connector_health`

لا نسجل نصوص العملاء والأسرار في INFO Logs.

# **الجزء الثامن عشر: معايير التطوير المقترحة لعام 2027**

التاريخ الحالي هو ديسمبر 2026، لذلك لا يمكن الجزم بمعايير مستقبلية لم تُعتمد بعد. المقصود هنا تصميم Forward-compatible يستند إلى المعايير والممارسات المعروفة حاليًا، ويُراجع عند بدء التنفيذ.

## **70. Backend Engineering**

| المجال             | التوصية                                                                      |
| ------------------ | ---------------------------------------------------------------------------- |
| Python             | الالتزام بإصدار يدعمه مشروع PELDRUN وبيئة التوزيع، وعدم فرض ترقية غير مختبرة |
| Package Management | uv مع Lock File                                                              |
| API                | FastAPI + Pydantic v2 + OpenAPI                                              |
| Database           | SQLite WAL كبداية                                                            |
| ORM                | SQLAlchemy 2                                                                 |
| Migrations         | Alembic                                                                      |
| Typing             | Pyright Strict                                                               |
| Lint               | Ruff                                                                         |
| Testing            | pytest + Hypothesis                                                          |
| Architecture       | Hexagonal + Modular Monolith                                                 |
| Logging            | Structured JSON                                                              |
| Telemetry          | OpenTelemetry                                                                |
| API Errors         | RFC 9457                                                                     |
| IDs                | UUIDv7                                                                       |
| Security           | OWASP ASVS وOWASP Top 10 for LLM Applications                                |
| Supply Chain       | SBOM + Dependency Locking + Package Hash Validation                          |

لا أفرض Python 3.13+ دون التأكد من توافق كل تبعيات PELDRUN ومزودي النماذج معه. إصدار Python يجب أن يُختار وفق مصفوفة توافق حقيقية.

## **71. Frontend Engineering**

| المجال               | التوصية                                                           |
| -------------------- | ----------------------------------------------------------------- |
| Framework            | Next.js App Router الحالي                                         |
| Language             | TypeScript Strict                                                 |
| API Contracts        | OpenAPI Generated Types                                           |
| Server Communication | BFF                                                               |
| Server State         | الاستفادة من نمط الحالة الحالي أو TanStack Query بعد فحص التبعيات |
| Live Updates         | SSE في البداية                                                    |
| Forms                | Schema-driven Forms                                               |
| UI                   | المكونات الحالية                                                  |
| Localization         | RTL/LTR                                                           |
| Validation           | Client + Server                                                   |
| Testing              | Component + Playwright                                            |

لا نضيف مكتبات Frontend لمجرد أنها شائعة؛ يجب أن يكون هناك احتياج واضح.

## **72. معايير البيانات والأمان**

- Least Privilege.
- Defense in Depth.
- Data Minimization.
- Explicit Authorization.
- Versioned Schemas.
- Immutable Execution Snapshots.
- Idempotent Actions.
- Secure Secret Storage.
- Safe File Processing.
- Auditability.
- Data Retention.
- Reproducible Builds.

# **الجزء التاسع عشر: قرارات يجب تثبيتها قبل التنفيذ**

هذه القرارات هي التي تمنع إعادة التصميم لاحقًا.

| القرار             | التوصية                                             |
| ------------------ | --------------------------------------------------- |
| استقلال Automation | عملية مستقلة                                        |
| مكان المشروع       | مجلد `automation/` خارج `backend/` و`frontend/`     |
| DB                 | SQLite WAL                                          |
| Workflow Engine    | عام وليس Support-only                               |
| Trigger            | Schedule / Event / Condition / Manual               |
| Project Context    | Adapters إلى الأنظمة الحالية                        |
| Memory             | إعادة استخدام النظام الموجود                        |
| Knowledge          | مصدر المشروع الحالي + Derived Index                 |
| Notebook           | قراءة ملفات Markdown الحالية                        |
| Tasks              | إعادة استخدام TaskManager وتوسيع واجهاته عند الحاجة |
| LLM                | Existing Provider Infrastructure                    |
| Connector Runtime  | منفصل عن Provider Runtime                           |
| Connector SDK      | عقد مبكر                                            |
| Support Cases      | Application مستقلة فوق Core                         |
| Queue              | SQLite Durable Queue                                |
| Delivery           | Transactional Outbox                                |
| Security           | Policy Broker                                       |
| Frontend           | قسم Automation مستقل                                |
| Global / Project   | دعم الاثنين                                         |
| Workflow Builder   | Structured Editor أولًا                             |
| Microservices      | لا حاجة لها الآن                                    |

# **الجزء العشرون: تعريف الإنجاز النهائي**

لا نعتبر المنصة مكتملة لمجرد أن Telegram يرسل رسالة عند وصول حدث.

يجب أن تحقق جميع النقاط التالية:

**Automation Core**

- إنشاء وتعديل وإصدار Automation.
- تعريف Workflow عام.
- Manual / Event / Schedule Triggers.
- Durable Runs.
- Step-level Recovery.
- Retry وIdempotency.
- Concurrency Policies.

**Project Integration**

- Memory Retrieval.
- Knowledge Retrieval.
- Notebook Retrieval.
- Project Instructions.
- Tasks Read/Create/Update.
- Model Infrastructure Integration.
- Project Isolation.

**Connectors**

- Connector Manifest.
- Connector SDK.
- Connector Runtime.
- Connections.
- Secret Management.
- Inbound Events.
- Outbound Delivery.

**Support Application**

- Contacts.
- Cases.
- Message Timeline.
- Case Matching.
- AI Drafts.
- Policy Decisions.
- Approvals.
- Escalation.
- Task Integration.

**Operations**

- Autostart.
- Crash Recovery.
- Backup / Restore.
- Logs / Metrics / Traces.
- Security Tests.
- E2E Tests.
- LLM Evaluations.
- Windows Compatibility.

# **القرار الهندسي النهائي**

أرى أن هذه هي البنية المناسبة لمنصة PELDRUN Automation:

# **PELDRUN Automation**

Independent Event-Driven Workflow Platform

**Automation Core**

Definitions · Workflow · Runtime

**Trigger System**

Schedule · Event · Condition

**Integration Platform**

Connectors · Models · Project Adapters

**Governance**

Policies · Approval · Security

**Support Application**

Contacts · Cases · Messages

**Operations**

Persistence · Recovery · Observability



**ترتيب التنفيذ الذي أوصي بالالتزام به:** التدقيق أولًا، ثم النواة الدائمة، ثم Workflow Engine، ثم التكامل مع أنظمة المشروع والنماذج، ثم السياسات والموصلات، ثم تطبيق Support، ثم الواجهة والتشغيل الإنتاجي.

بهذا يمكن اختبار كل مرحلة منفردة، ويمكن إيقاف التطوير بعد أي مرحلة دون ترك النظام في حالة تعتمد على أجزاء غير مكتملة من مراحل لاحقة.
