# PELDRUN — Engineering Upgrade & Implementation Blueprint

## ترقية نظام Automation إلى Visual Workflow Platform

**Document Type:** Technical Architecture & Implementation Specification
**Project:** Peldrun
**Target:** Visual Automation Builder comparable to n8n
**Backend:** Python / FastAPI / SQLAlchemy / Async Workers
**Frontend:** Next.js / React / TypeScript / Tailwind
**Workflow Engine:** Directed Acyclic Graph (DAG) with durable execution
**Research cutoff:** December 6, 2026
**Implementation strategy:** Modular Monolith + Ports and Adapters + Versioned Graph Execution

---

# 1. الرؤية الهندسية والهدف النهائي

الهدف هو تطوير Peldrun Automation من محرر Workflow يعتمد على قائمة من الخطوات إلى منصة أتمتة مرئية متكاملة.

يجب أن يتمكن المستخدم من:

1. إنشاء Workflow من مساحة رسم مرئية.
2. إضافة Nodes عن طريق السحب والإفلات.
3. توصيل النود من خلال Inputs وOutputs.
4. التحكم في مسارات Success وFailure وCondition.
5. إعداد كل Node من لوحة جانبية ديناميكية.
6. ربط النود ببيانات النود السابقة.
7. استخدام Credentials والاتصالات الموجودة في Peldrun.
8. تنفيذ Workflow خطوة بخطوة.
9. اختبار Node منفردة قبل تشغيل كامل Workflow.
10. متابعة التنفيذ بصورة مباشرة.
11. مشاهدة Input وOutput وLogs لكل Node.
12. إيقاف التنفيذ واستكماله وإعادة المحاولة.
13. حفظ Draft ونشر Published Version.
14. إنشاء Nodes جديدة من خلال نظام إضافات.
15. إنشاء Integrations جديدة دون تعديل المحرك الأساسي.
16. تشغيل عدة Workflows في الوقت نفسه مع التحكم في الموارد.

## 1.1 النتيجة المعمارية

يجب أن تكون هناك خمسة أنظمة منفصلة منطقياً:

| النظام | المسؤولية |
|---|---|
| Visual Editor | الرسم والتحرير وإدارة مواضع النود |
| Node Registry | تسجيل النود وتعريف أنواعها وإعداداتها |
| Workflow Compiler | تحويل الرسم إلى صيغة تنفيذية والتحقق منه |
| Workflow Runtime | تنفيذ الرسم والتحكم في المسارات |
| Execution Observability | تسجيل ومراقبة التنفيذ والأخطاء |

لا يجوز أن تصبح React Flow هي محرك التنفيذ.

React Flow مسؤولة عن الرسم والتفاعل فقط، بينما يكون Backend هو المصدر الموثوق لتعريف Workflow والتحقق والتنفيذ.

---

# 2. نتائج فحص البنية الحالية

تمت مراجعة المستودع:

https://github.com/glimpsesite/peldrun

والملفات الأساسية:

- `frontend/src/features/automation`
- `frontend/src/app/automations`
- `backend/omweb/automation`

## 2.1 ما يمكن إعادة استخدامه

### Frontend

يوجد:

- `WorkflowEditor.tsx`
- `WorkflowStepEditor.tsx`
- `AutomationForm.tsx`
- `TriggerEditor.tsx`
- `Execution` components
- `ConnectorManifestCard.tsx`
- `frontend/src/features/automation/api`
- `frontend/src/features/automation/lib/schema-form.ts`

### Backend

يوجد:

- `domain/workflow/definition.py`
- `domain/workflow/step.py`
- `domain/workflow/graph.py`
- `domain/workflow/validator.py`
- `application/workflows/compile.py`
- `application/workflows/execute.py`
- `application/workflows/step_dispatcher.py`
- `connectors/manifest.py`
- `connectors/registry.py`
- `connectors/runner.py`
- `connectors/supervisor.py`
- `application/runs`
- `workers/run_worker.py`

كما توجد بنية مستقلة للاتصالات والموافقات والجدولة والتنفيذ.

## 2.2 المشكلات التي يجب معالجتها قبل التوسع

### المشكلة الأولى: المحرر ليس Graph Editor

الملف:

`frontend/src/features/automation/components/WorkflowEditor.tsx`

يعتمد على قائمة Steps، وليس على Nodes وEdges.

والملف:

`WorkflowStepEditor.tsx`

يعرض إعدادات JSON وحقول الانتقال بصورة يدوية.

الحل: استبدال تجربة التحرير بـ React Flow، مع الاحتفاظ بمحول Legacy يدعم البيانات القديمة.

### المشكلة الثانية: التنفيذ لا يتبع Graph فعلياً

في:

`backend/omweb/automation/application/workflows/execute.py`

يوجد مرور على:

`workflow.steps`

بترتيب القائمة.

هذا لا يحقق تنفيذ Graph اعتماداً على المسارات الفعلية.

المطلوب هو Scheduler يحدد النود التي أصبحت جاهزة للتنفيذ بناءً على حالة الحواف ومخرجات النود السابقة.

### المشكلة الثالثة: Condition غير مكتملة

في:

`backend/omweb/automation/application/workflows/step_dispatcher.py`

تنفيذ Condition الحالي يختار أول Branch.

يجب أن يتم تقييم الشرط الفعلي وإرجاع المخرج الموافق له.

### المشكلة الرابعة: Node Types غير مكتملة

توجد تعريفات:

- `PARALLEL`
- `MERGE`
- `LOOP`

لكنها ليست مدعومة في قائمة V1 التنفيذية ولا تحتوي على تنفيذ كامل.

يجب عدم عرض Node على أنها جاهزة للتشغيل إذا لم يكن لها Backend Handler.

### المشكلة الخامسة: بيانات الواجهة لا تنتقل بالكامل عبر API

يوجد `metadata_json` في `workflow_versions` ويحفظ Metadata، لكن واجهة Workflow الحالية لا تعيد كل بيانات الإصدار من خلال API.

يجب توسيع عقد API لدعم بيانات Canvas وGraph Version.

### المشكلة السادسة: لا يوجد فصل كافٍ بين Draft وPublished

حفظ إصدار جديد يحدث حالياً ضمن نموذج الإصدارات غير القابلة للتعديل.

يجب تطوير مفهوم Draft وPublished دون تغيير تاريخ التنفيذ السابق أو التأثير في Workflows المنشورة.

---

# 3. القرارات المعمارية الأساسية

## ADR-001: Modular Monolith بدلاً من Microservices

لن ننقل كل ميزة إلى خدمة مستقلة.

سيظل Automation Module داخل Backend الحالي، مع تقسيم واضح إلى:

- Domain
- Application
- Ports
- Adapters
- API
- Workers

السبب: المشروع يحتوي بالفعل على هذه المعمارية، وبدء Microservices الآن سيضيف تكلفة تشغيل واتصالات وتنسيق Distributed Transactions دون ضرورة مثبتة.

يتم الفصل المنطقي أولاً، ويمكن فصل Workers أو Connector Runtime إلى عمليات مستقلة عند الحاجة.

## ADR-002: Graph هو المصدر الرسمي للتنفيذ

تعريف Workflow الجديد سيكون:

- Nodes
- Edges
- Parameters
- Node Versions
- UI Metadata

لا تكون قائمة React Flow أو ترتيب ظهور النود هي مصدر منطق التنفيذ.

## ADR-003: تعريف Node مستقل عن شكلها

هناك ثلاثة أشياء مختلفة:

1. Node Definition في Backend.
2. Node Component في Frontend.
3. Node Executor في Runtime.

يجب ألا تعتمد واحدة منها مباشرة على الأخرى.

مثلاً:

`telegram.sendMessage`

له تعريف Inputs وOutputs، ومكون رسومي، ومنفذ Backend.

إذا تغير شكل المكون الرسومي، فلن نحتاج تغيير منطق الإرسال.

## ADR-004: Versioned Execution

كل Run يرتبط بإصدار محدد لا يتغير حتى انتهاء التنفيذ.

تعديل Draft لا يؤثر على Run قديم ولا يغيّر Graph المنشور.

## ADR-005: Durable Execution

كل انتقال مهم في التنفيذ يجب أن يكون محفوظاً.

لا تعتمد استعادة التنفيذ على ذاكرة Worker.

يجب الاستفادة من مبادئ Durable Execution وEvent History الموثقة في Temporal، مع تطويرها داخل المحرك الحالي تدريجياً.

مرجع: https://docs.temporal.io/durable-execution

## ADR-006: Node Registry مركزي

كل Node جديدة يجب أن تسجل من خلال Registry.

ممنوع كتابة شروط موزعة في الواجهة والمحرك مثل:

`if node.type == "telegram"`

يجب أن يعتمد النظام على Definition وHandler مسجلين.

## ADR-007: استخدام JSON Schema للعقود

كل Node لها Schema موحد للمدخلات والإعدادات والمخرجات.

ويستخدم JSON Schema للتحقق من البيانات، مع UI Metadata لتحديد طريقة عرض الحقول.

---

# 4. المعمارية النهائية المقترحة

```text
                    PELDRUN AUTOMATION
                            |
             +--------------+--------------+
             |                             |
        FRONTEND                       BACKEND
             |                             |
    Visual Workflow Editor           Automation API
             |                             |
    +--------+---------+             +-----+------+
    |        |         |             |            |
 Canvas  Node Library  Config      Node Catalog  Workflow API
    |        |         |             |            |
    +--------+---------+             +-----+------+
             |                             |
       Graph State                    Graph Compiler
             |                             |
       Graph Adapter                  Graph Validator
             |                             |
       API Persistence                      |
             |                         Workflow Graph
             |                             |
             +-----------------------------+
                                           |
                                    Execution Planner
                                           |
                                    Execution Scheduler
                                           |
                                    Node Registry
                                           |
                                    Node Executors
                                           |
                  +------------------------+--------------------+
                  |                        |                    |
              Core Nodes              AI Nodes             Connector Nodes
                  |                        |                    |
              Logic Engine            Model Gateway      Connector Runtime
                  |                        |                    |
                  +------------------------+--------------------+
                                           |
                                    Durable Queue
                                           |
                                        Workers
                                           |
                                   Execution Database
                                           |
                                  Event / Trace Stream
                                           |
                                Frontend Execution Viewer
```

## 4.1 تدفق العمل

1. المستخدم يضيف Node إلى Canvas.
2. الواجهة تطلب Node Definition من Node Catalog.
3. الواجهة تعرض المكون المناسب من UI Registry.
4. المستخدم يحدد Parameters.
5. المستخدم يربط Outputs مع Inputs.
6. الواجهة تحفظ Graph Version كمسودة.
7. Backend يتحقق من الرسم.
8. Compiler يبني Execution Plan.
9. عند النشر يتم تثبيت Published Version.
10. عند وصول Trigger ينشأ Run جديد.
11. Worker يحمل الإصدار المثبت.
12. Scheduler يحدد النود الجاهزة.
13. Executor يشغّل النود.
14. النتيجة تحفظ في قاعدة البيانات.
15. يتم تفعيل الحواف المختارة.
16. يستمر التنفيذ حتى الوصول إلى حالة نهائية.

---

# 5. مخطط الملفات المراد تعديلها

هذا هو مخطط التعديل على الملفات الموجودة فعلياً.

```text
peldrun/
|
+-- frontend/
|   |
|   +-- package.json
|   |     [تعديل]
|   |     إضافة @xyflow/react و elkjs
|   |
|   +-- src/
|       |
|       +-- app/
|       |   |
|       |   +-- automations/
|       |       |
|       |       +-- [id]/
|       |           |
|       |           +-- edit/
|       |               |
|       |               +-- page.tsx
|       |                    [تعديل]
|       |                    دمج Workflow Editor الجديد
|       |
|       +-- features/
|           |
|           +-- automation/
|               |
|               +-- types.ts
|               |    [تعديل]
|               |
|               +-- api/
|               |    |
|               |    +-- client.ts
|               |    |    [تعديل]
|               |    |
|               |    +-- hooks.ts
|               |    |    [تعديل]
|               |    |
|               |    +-- query-keys.ts
|               |    |    [تعديل]
|               |    |
|               |    +-- schema.d.ts
|               |         [إعادة توليد من OpenAPI]
|               |
|               +-- components/
|               |    |
|               |    +-- WorkflowEditor.tsx
|               |    |    [استبدال واجهة القائمة بالمحرر المرئي]
|               |    |
|               |    +-- WorkflowStepEditor.tsx
|               |         [نقل إلى Legacy أو إلغاء بعد الترحيل]
|               |
|               +-- lib/
|                    |
|                    +-- schema-form.ts
|                         [إعادة استخدام/توسيع]
|
+-- backend/
    |
    +-- omweb/
        |
        +-- automation/
            |
            +-- api/
            |   |
            |   +-- v1/
            |       |
            |       +-- workflows.py
            |       |    [تعديل]
            |       |
            |       +-- runs.py
            |       |    [تعديل]
            |       |
            |       +-- connectors.py
            |       |    [تعديل]
            |       |
            |       +-- router.py
            |            [تعديل]
            |
            +-- domain/
            |   |
            |   +-- workflow/
            |   |   |
            |   |   +-- definition.py
            |   |   |    [توسيع دعم Graph Versions]
            |   |   |
            |   |   +-- step.py
            |   |   |    [Legacy compatibility]
            |   |   |
            |   |   +-- graph.py
            |   |        [توسيع/إضافة Graph V2]
            |   |
            |   +-- execution/
            |       |
            |       +-- run.py
            |       |    [توسيع حالات التنفيذ]
            |       |
            |       +-- step_run.py
            |            [توسيع بيانات تشغيل Node]
            |
            +-- application/
            |   |
            |   +-- workflows/
            |   |   |
            |   |   +-- compile.py
            |   |   |    [ربط Graph Compiler]
            |   |   |
            |   |   +-- execute.py
            |   |   |    [تحويل إلى Graph Runtime]
            |   |   |
            |   |   +-- step_dispatcher.py
            |   |        [إعادة تصميم على أساس Node Registry]
            |   |
            |   +-- automations/
            |        [توسيع دورة النشر]
            |
            +-- connectors/
            |   |
            |   +-- manifest.py
            |   |    [توسيع Node Capabilities]
            |   |
            |   +-- registry.py
            |   |    [ربط تعريفات Connectors بالنود]
            |   |
            |   +-- runner.py
            |        [تحسين حدود التشغيل والتحكم]
            |
            +-- workers/
                |
                +-- run_worker.py
                     [تحديث طريقة تشغيل Graph Runs]
```

ملاحظة: لا تعدّل `schema.d.ts` يدوياً باعتبارها الملف الرئيسي للعقود؛ يجب توليدها من OpenAPI بعد تحديث Backend.

---

# 6. مخطط الملفات الجديدة

## 6.1 Frontend

```text
frontend/src/features/automation/
|
+-- editor/
|   |
|   +-- index.ts
|   |
|   +-- types/
|   |   |
|   |   +-- graph.ts
|   |   +-- node.ts
|   |   +-- edge.ts
|   |   +-- execution.ts
|   |
|   +-- components/
|   |   |
|   |   +-- WorkflowCanvas.tsx
|   |   +-- NodeShell.tsx
|   |   +-- NodeLibrary.tsx
|   |   +-- NodeSearch.tsx
|   |   +-- NodeConfigPanel.tsx
|   |   +-- EditorToolbar.tsx
|   |   +-- WorkflowHeader.tsx
|   |   +-- ValidationPanel.tsx
|   |   +-- ExecutionPanel.tsx
|   |   +-- ExecutionTimeline.tsx
|   |   +-- DebugPanel.tsx
|   |   |
|   |   +-- nodes/
|   |   |   |
|   |   |   +-- TriggerNode.tsx
|   |   |   +-- ActionNode.tsx
|   |   |   +-- ConditionNode.tsx
|   |   |   +-- AiNode.tsx
|   |   |   +-- TransformNode.tsx
|   |   |   +-- DelayNode.tsx
|   |   |   +-- ApprovalNode.tsx
|   |   |   +-- MergeNode.tsx
|   |   |   +-- LoopNode.tsx
|   |   |   +-- EndNode.tsx
|   |   |
|   |   +-- edges/
|   |       |
|   |       +-- WorkflowEdge.tsx
|   |       +-- EdgeToolbar.tsx
|   |
|   +-- registry/
|   |   |
|   |   +-- node-ui-registry.ts
|   |   +-- node-icons.ts
|   |   +-- node-categories.ts
|   |
|   +-- adapters/
|   |   |
|   |   +-- graph-to-react-flow.ts
|   |   +-- react-flow-to-graph.ts
|   |   +-- legacy-workflow-adapter.ts
|   |
|   +-- store/
|   |   |
|   |   +-- editor-store.ts
|   |   +-- execution-store.ts
|   |
|   +-- hooks/
|   |   |
|   |   +-- use-workflow-autosave.ts
|   |   +-- use-workflow-validation.ts
|   |   +-- use-workflow-execution.ts
|   |   +-- use-node-catalog.ts
|   |
|   +-- lib/
|       |
|       +-- graph-validation.ts
|       +-- graph-layout.ts
|       +-- node-form-schema.ts
|       +-- graph-diff.ts
|       +-- graph-serialization.ts
|       +-- expression-parser.ts
|       +-- connection-validation.ts
```

### مسؤولية كل جزء

- `components`: المكونات المرئية.
- `registry`: ربط Node Type بالمكون الرسومي.
- `adapters`: تحويل البيانات بين Graph API وReact Flow.
- `store`: الحالة المحلية للمحرر.
- `hooks`: التعامل مع API والحفظ والتنفيذ.
- `lib`: الدوال النقية والتحقق والتحويل.

ممنوع وضع قواعد تنفيذ Backend داخل مكونات React.

## 6.2 Backend

```text
backend/omweb/automation/
|
+-- domain/
|   |
|   +-- workflow/
|   |   |
|   |   +-- graph_node.py
|   |   +-- graph_edge.py
|   |   +-- graph_definition.py
|   |   +-- graph_validation.py
|   |   +-- graph_version.py
|   |
|   +-- nodes/
|   |   |
|   |   +-- definition.py
|   |   +-- ports.py
|   |   +-- capabilities.py
|   |
|   +-- execution/
|       |
|       +-- node_state.py
|       +-- execution_event.py
|       +-- execution_checkpoint.py
|
+-- application/
|   |
|   +-- nodes/
|   |   |
|   |   +-- catalog.py
|   |   +-- register.py
|   |   +-- resolve.py
|   |   +-- validate_config.py
|   |
|   +-- workflows/
|   |   |
|   |   +-- graph_compile.py
|   |   +-- graph_plan.py
|   |   +-- graph_scheduler.py
|   |   +-- graph_execute.py
|   |   +-- graph_resume.py
|   |   +-- graph_cancel.py
|   |   +-- graph_retry.py
|   |   +-- graph_events.py
|   |   +-- legacy_adapter.py
|   |   +-- publish.py
|   |
|   +-- executions/
|       |
|       +-- start_execution.py
|       +-- test_execution.py
|       +-- execution_inspector.py
|
+-- ports/
|   |
|   +-- node_catalog.py
|   +-- node_executor.py
|   +-- execution_event_repository.py
|   +-- graph_repository.py
|   +-- execution_scheduler.py
|
+-- adapters/
|   |
|   +-- node_registry/
|   |   |
|   |   +-- static_registry.py
|   |   +-- connector_registry_adapter.py
|   |
|   +-- connector_runtime/
|   |   |
|   |   +-- node_adapter.py
|   |
|   +-- persistence/
|       |
|       +-- models/
|       |   |
|       |   +-- workflow.py
|       |   +-- execution.py
|       |
|       +-- repositories/
|           |
|           +-- workflow_repo.py
|           +-- execution_event_repo.py
|
+-- builtins/
|   |
|   +-- core/
|   |   |
|   |   +-- trigger.py
|   |   +-- condition.py
|   |   +-- transform.py
|   |   +-- delay.py
|   |   +-- merge.py
|   |   +-- loop.py
|   |   +-- end.py
|   |
|   +-- integrations/
|       |
|       +-- telegram/
|       |   +-- nodes.py
|       |
|       +-- email/
|       |   +-- nodes.py
|       |
|       +-- http/
|           +-- nodes.py
|
+-- api/v1/
|   |
|   +-- nodes.py
|   +-- workflow_graphs.py
|   +-- workflow_publish.py
|   +-- execution_events.py
|
+-- tests/
    |
    +-- unit/
    |   +-- test_graph_validation.py
    |   +-- test_graph_scheduler.py
    |   +-- test_node_registry.py
    |   +-- test_node_dispatcher.py
    |
    +-- integration/
    |   +-- test_graph_repository.py
    |   +-- test_graph_runtime.py
    |   +-- test_connector_nodes.py
    |
    +-- e2e/
        +-- test_visual_workflow.py
        +-- test_workflow_publish.py
        +-- test_execution_recovery.py
```

هذه هي الحدود المقترحة للملفات. لا ينبغي نسخ كل مجلد موجود إذا كان هناك مكون مكافئ بالفعل. يتم نقل المسؤوليات أو توسيع الملفات الموجودة بدلاً من خلق تطبيقات متكررة.

---

# 7. Graph Data Contract — أهم قرار في المشروع

يجب الاتفاق على تنسيق واحد بين Frontend وBackend قبل بناء المحرر.

## 7.1 نموذج Workflow Graph

مثال:

```json
{
  "schema_version": 2,
  "nodes": [
    {
      "id": "trigger_1",
      "type": "core.trigger.start",
      "version": 1,
      "position": {
        "x": 100,
        "y": 200
      },
      "parameters": {}
    },
    {
      "id": "condition_1",
      "type": "core.condition",
      "version": 1,
      "position": {
        "x": 400,
        "y": 200
      },
      "parameters": {
        "field": "{{trigger.status}}",
        "operator": "equals",
        "value": "approved"
      }
    },
    {
      "id": "telegram_1",
      "type": "telegram.sendMessage",
      "version": 1,
      "position": {
        "x": 750,
        "y": 100
      },
      "parameters": {
        "chat_id": "{{trigger.chat_id}}",
        "message": "Your request was approved"
      },
      "credential_refs": {
        "telegram": "connection_123"
      }
    },
    {
      "id": "end_1",
      "type": "core.end",
      "version": 1,
      "position": {
        "x": 1050,
        "y": 100
      },
      "parameters": {}
    }
  ],
  "edges": [
    {
      "id": "edge_1",
      "source": "trigger_1",
      "source_handle": "main",
      "target": "condition_1",
      "target_handle": "input"
    },
    {
      "id": "edge_2",
      "source": "condition_1",
      "source_handle": "true",
      "target": "telegram_1",
      "target_handle": "input"
    },
    {
      "id": "edge_3",
      "source": "telegram_1",
      "source_handle": "success",
      "target": "end_1",
      "target_handle": "input"
    }
  ],
  "ui": {
    "viewport": {
      "x": 0,
      "y": 0,
      "zoom": 1
    }
  }
}
```

## 7.2 لماذا source_handle مهم؟

لأن Node قد يكون لها عدة Outputs.

مثال Condition:

- true
- false
- error

مثال Action:

- success
- error

مثال Switch:

- case_1
- case_2
- default

لا يكفي تخزين `source` و`target` دون تحديد المخرج الذي يمثل الاتصال.

## 7.3 Port Contract

كل Node يجب أن تحدد Ports.

```python
from dataclasses import dataclass

@dataclass(frozen=True)
class PortDefinition:
    id: str
    direction: str
    data_type: str
    required: bool = False
    multiple: bool = False
```

مثال:

```python
ConditionPorts = (
    PortDefinition(
        id="input",
        direction="input",
        data_type="json"
    ),
    PortDefinition(
        id="true",
        direction="output",
        data_type="json"
    ),
    PortDefinition(
        id="false",
        direction="output",
        data_type="json"
    ),
)
```

يجب أن يعرف النظام نوع البيانات المقبولة عند كل اتصال.

أمثلة:

- String
- Number
- Boolean
- Object
- Array
- JSON
- Binary/File
- AI Message

لا تجعل جميع المنافذ تقبل أي بيانات بصورة عشوائية.

---

# 8. Node Definition & Node Registry

هذا هو قلب قابلية التوسع.

## 8.1 تعريف Node موحد

إنشاء:

`domain/nodes/definition.py`

مثال:

```python
from dataclasses import dataclass
from typing import Any

@dataclass(frozen=True)
class NodeDefinition:

    type_id: str
    version: int
    name: str
    category: str

    description: str

    input_schema: dict[str, Any]
    output_schema: dict[str, Any]

    input_ports: tuple
    output_ports: tuple

    ui_schema: dict[str, Any]

    executor_key: str

    capabilities: tuple[str, ...]

    supports_retry: bool = True
    supports_timeout: bool = True
    requires_credentials: bool = False
```

## 8.2 Node Registry

`application/nodes/catalog.py`

```python
class NodeCatalog:

    def __init__(self):
        self._nodes = {}

    def register(self, definition):

        key = (
            definition.type_id,
            definition.version
        )

        if key in self._nodes:
            raise ValueError(
                f"Node already registered: {key}"
            )

        self._nodes[key] = definition

    def get(self, type_id, version):

        key = (type_id, version)

        if key not in self._nodes:
            raise KeyError(
                f"Unknown node: {type_id}@{version}"
            )

        return self._nodes[key]

    def list_all(self):
        return list(self._nodes.values())
```

يتم تسجيل Node Definitions عند تهيئة Automation Application.

لا يتم استيراد ملفات Python مباشرة بناءً على أسماء مرسلة من المستخدم.

الـ Registry هو المسؤول الوحيد عن اختيار Handler معتمد.

## 8.3 Declarative وProgrammatic Nodes

اعتمد أسلوبين لتطوير النود:

### Declarative Node

للعمليات القياسية مثل:

- HTTP GET
- HTTP POST
- إرسال رسالة
- إنشاء سجل
- استدعاء REST API

يتكون من إعدادات Request وAuthentication وResponse Mapping.

### Programmatic Node

للعمليات التي تتطلب منطقاً خاصاً:

- Trigger
- AI Agent
- Complex Transform
- Polling
- Streaming
- التعامل مع ملفات
- التعامل مع خدمات لا تستخدم REST

التصميم يتماشى مع التفريق الموجود في توثيق n8n بين Declarative وProgrammatic Node Development.

المرجع:

https://github.com/n8n-io/n8n-docs/blob/main/docs/connect/create-nodes/plan-your-node/choose-a-node-building-style.md

---

# 9. Frontend Architecture

## 9.1 المكتبات المعتمدة

أوصي باستخدام:

| المكتبة | الوظيفة |
|---|---|
| @xyflow/react | Visual Graph Editor |
| elkjs | Automatic Layout |
| Zustand | Editor State |
| TanStack Query | Server State |
| Zod | Frontend Validation |
| Tailwind | Styling |
| Lucide | Node Icons |

المشروع يستخدم بالفعل Zustand وZod وTanStack Query.

المطلوب إضافته:

```bash
cd frontend

npm install @xyflow/react elkjs
```

ثم تسجيل CSS في ملف CSS الرئيسي:

```css
@import "@xyflow/react/style.css";
```

راجع ترتيب استيراد CSS حسب إعدادات Tailwind الحالية.

المراجع:

- https://reactflow.dev/learn
- https://reactflow.dev/ui/templates/workflow-editor
- https://github.com/kieler/elkjs

مهم: قالب React Flow الرسمي الخاص بالـ Workflow Editor يستخدم Next.js وTailwind وZustand وELKjs، ولذلك هو مرجع مناسب لهيكل المحرر، وليس سبباً لإعادة بناء Frontend بالكامل.

## 9.2 WorkflowCanvas

`editor/components/WorkflowCanvas.tsx`

مثال مبدئي:

```tsx
"use client";

import {
  ReactFlow,
  Background,
  Controls,
  MiniMap,
  addEdge,
  BackgroundVariant,
} from "@xyflow/react";

import {
  useCallback
} from "react";

import {
  useEditorStore
} from "../store/editor-store";

import {
  nodeTypes
} from "../registry/node-ui-registry";

export function WorkflowCanvas() {

  const nodes = useEditorStore(
    state => state.nodes
  );

  const edges = useEditorStore(
    state => state.edges
  );

  const setNodes = useEditorStore(
    state => state.setNodes
  );

  const setEdges = useEditorStore(
    state => state.setEdges
  );

  const onNodesChange =
    useEditorStore(state => state.onNodesChange);

  const onEdgesChange =
    useEditorStore(state => state.onEdgesChange);

  const onConnect = useCallback((connection) => {

    setEdges(
      addEdge(connection, useEditorStore.getState().edges)
    );

  }, [setEdges]);

  return (

    <div className="w-full h-full">

      <ReactFlow
        nodes={nodes}
        edges={edges}

        nodeTypes={nodeTypes}

        onNodesChange={onNodesChange}
        onEdgesChange={onEdgesChange}
        onConnect={onConnect}

        fitView

        deleteKeyCode={[
          "Backspace",
          "Delete"
        ]}

      >

        <Background
          variant={BackgroundVariant.Dots}
        />

        <Controls />

        <MiniMap />

      </ReactFlow>

    </div>

  );
}
```

هذا مثال للهيكل الأولي. يجب استكماله بالتحقق من الاتصالات قبل إضافتها، والتعامل مع التغييرات والاختيارات والحفظ في Store موحد.

يجب أيضاً استخدام `nodeTypes` ثابتة خارج React Component لمنع إعادة إنشاء Registry عند كل Render.

## 9.3 Node UI Registry

`editor/registry/node-ui-registry.ts`

```tsx
import { TriggerNode } from "../components/nodes/TriggerNode";
import { ConditionNode } from "../components/nodes/ConditionNode";
import { ActionNode } from "../components/nodes/ActionNode";
import { AiNode } from "../components/nodes/AiNode";

export const nodeTypes = {

  triggerNode: TriggerNode,

  conditionNode: ConditionNode,

  actionNode: ActionNode,

  aiNode: AiNode,

};
```

يتم تحويل `type_id` القادم من Node Catalog إلى UI Type مناسب.

لا يتم السماح لاسم Type عشوائي من API بالتحول إلى مكون React يتم تحميله ديناميكياً دون Registry موثوق.

## 9.4 Custom Node

مثال Condition Node:

```tsx
import {
  Handle,
  Position
} from "@xyflow/react";

export function ConditionNode({ data }) {

  return (

    <div className="rounded-xl border bg-card min-w-48 shadow-sm">

      <Handle
        type="target"
        position={Position.Left}
        id="input"
      />

      <div className="p-3">

        <div className="font-semibold">
          {data.label}
        </div>

        <div className="text-xs text-muted-foreground">
          {data.description}
        </div>

      </div>

      <div className="flex justify-between px-3 pb-3">

        <span>True</span>
        <span>False</span>

      </div>

      <Handle
        type="source"
        position={Position.Right}
        id="true"
        style={{ top: "60%" }}
      />

      <Handle
        type="source"
        position={Position.Right}
        id="false"
        style={{ top: "85%" }}
      />

    </div>

  );
}
```

استخدام IDs ثابتة لكل Handle أمر ضروري للتمييز بين المسارات.

المرجع:

https://reactflow.dev/learn/customization/handles

## 9.5 Node Configuration Panel

`editor/components/NodeConfigPanel.tsx`

لا تنشئ Configuration Component منفصلاً لكل Node.

يجب أن يكون لديك Dynamic Schema Form.

الآلية:

1. المستخدم يختار Node.
2. Frontend يقرأ `input_schema`.
3. يقرأ `ui_schema`.
4. يبني الحقول تلقائياً.
5. يطبق Defaults.
6. يتحقق من البيانات.
7. يحفظ Parameters داخل Node Configuration.

مثال UI Schema:

```json
{
  "fields": [
    {
      "name": "chat_id",
      "type": "text",
      "label": "Chat ID",
      "required": true
    },
    {
      "name": "message",
      "type": "textarea",
      "label": "Message",
      "required": true
    }
  ]
}
```

أنواع الحقول المقترحة:

- Text
- Textarea
- Number
- Boolean
- Select
- MultiSelect
- Credential Selector
- Resource Selector
- Expression Editor
- JSON Editor
- File Selector
- Model Selector

يجب أن تكون كلمة المرور والـ API Tokens حقول Secrets، وليس Values عادية يمكن حفظها في Workflow Graph.

---

# 10. Graph Compiler & Validator

المرحلة التالية هي تحويل الرسم إلى Graph صالح للتنفيذ.

## 10.1 مسؤولية Compiler

`application/workflows/graph_compile.py`

يجب أن ينفذ:

1. Parse Graph.
2. التحقق من Version.
3. التحقق من Node Definitions.
4. التحقق من Node Configuration.
5. التحقق من Inputs وOutputs.
6. التحقق من Connections.
7. تحليل المسارات.
8. كشف الدورات.
9. كشف النود غير المتصلة.
10. بناء Execution Plan.

## 10.2 أنواع الأخطاء

مثال:

```python
class GraphIssue:

    def __init__(
        self,
        code,
        message,
        node_id=None,
        edge_id=None,
        severity="error"
    ):

        self.code = code
        self.message = message
        self.node_id = node_id
        self.edge_id = edge_id
        self.severity = severity
```

أمثلة:

| Code | المعنى |
|---|---|
| duplicate_node_id | ID مكرر |
| unknown_node_type | Node غير مسجلة |
| unsupported_node_version | إصدار غير مدعوم |
| missing_required_input | Input مطلوب |
| invalid_connection | اتصال غير صالح |
| invalid_port | Handle غير موجود |
| incompatible_data_type | أنواع البيانات غير متوافقة |
| missing_trigger | لا توجد نقطة بداية |
| multiple_triggers | يوجد أكثر من Entry Node |
| cycle_detected | دورة غير مسموحة |
| unreachable_node | Node غير قابلة للوصول |
| no_terminal_path | المسار لا يصل إلى نهاية |
| missing_credentials | الاتصال غير محدد |
| permission_denied | العملية غير مصرح بها |

## 10.3 Cycle Detection

يتم استخدام Directed Graph Analysis.

في الإصدار الأول امنع الدورات العشوائية.

الـ Loop سيكون Node مخصصاً بحد أقصى للتكرار، ولا يعتمد على وصل Nodes عادية في دورة لا نهائية.

مثال مبدئي:

```python
from collections import defaultdict, deque

def validate_graph(nodes, edges):

    node_ids = {
        node.id for node in nodes
    }

    adjacency = defaultdict(list)

    indegree = {
        node_id: 0
        for node_id in node_ids
    }

    for edge in edges:

        if edge.source not in node_ids:
            raise ValueError("Invalid source")

        if edge.target not in node_ids:
            raise ValueError("Invalid target")

        adjacency[edge.source].append(edge.target)

        indegree[edge.target] += 1

    queue = deque(
        node_id
        for node_id, degree in indegree.items()
        if degree == 0
    )

    visited = 0

    while queue:

        node_id = queue.popleft()

        visited += 1

        for target in adjacency[node_id]:

            indegree[target] -= 1

            if indegree[target] == 0:
                queue.append(target)

    if visited != len(node_ids):
        raise ValueError("Cycle detected")

    return True
```

هذا نموذج لاختبار DAG فقط. يجب إضافة قواعد Entry Node وBranch وJoin وReachability قبل اعتباره Graph Validator كاملاً.

## 10.4 التحقق من Branches

مثلاً:

```text
Condition
   |
   +---- true ----> Send Email
   |
   +---- false ---> End
```

إذا لم يوجد Edge لأحد Outputs، يجب إظهار تحذير أو خطأ بحسب نوع الـ Node وسياسة المسارات.

لا يجوز أن يعامل المحرك كل المسارات باعتبارها Main تلقائياً.

---

# 11. Graph Execution Engine

هذه أخطر مرحلة وأهمها.

لا يكفي تحويل Steps إلى Nodes. يجب بناء Scheduler حقيقي.

## 11.1 نموذج حالة Node

```python
from enum import StrEnum

class NodeExecutionStatus(StrEnum):

    WAITING = "waiting"

    READY = "ready"

    RUNNING = "running"

    WAITING_APPROVAL = "waiting_approval"

    RETRY_SCHEDULED = "retry_scheduled"

    SUCCEEDED = "succeeded"

    FAILED = "failed"

    SKIPPED = "skipped"

    CANCELLED = "cancelled"
```

## 11.2 Scheduler

المسؤوليات:

- تحديد النود الجاهزة.
- منع تشغيل Node قبل استيفاء Dependencies.
- احترام Branches.
- دعم Parallel Execution.
- انتظار Merge Inputs.
- التحكم في Concurrency.
- دعم Retry.
- احترام Cancellation.
- حفظ Checkpoints.

## 11.3 نموذج التنفيذ الصحيح

مثال:

```text
          Trigger
             |
          Condition
          /       \
       true       false
        |           |
    Telegram       End
        |
       End
```

عند صدور نتيجة Condition:

```json
{
  "selected_outputs": [
    "true"
  ],
  "output": {
    "matched": true
  }
}
```

يتم تفعيل Edge المرتبطة بـ `true` فقط.

يتم تسجيل المسار الآخر باعتباره غير مختار، حتى لا ينتظر Join لاحقاً مساراً لن يتم تشغيله.

## 11.4 Node Executor Interface

`ports/node_executor.py`

```python
from typing import Protocol

class NodeExecutor(Protocol):

    async def execute(
        self,
        context,
        node,
        inputs,
        parameters
    ):

        ...
```

## 11.5 Node Result

```python
from dataclasses import dataclass
from typing import Any

@dataclass
class NodeResult:

    output: dict[str, Any]

    selected_outputs: tuple[str, ...]

    metadata: dict[str, Any] | None = None
```

Condition يعيد true أو false.

Action يعيد success أو error وفق نتيجة التنفيذ.

Transform يعيد main.

## 11.6 Graph Scheduler Pseudocode

`application/workflows/graph_scheduler.py`

```python
async def execute_graph(run, graph, runtime):

    state = await runtime.load_checkpoint(run.id)

    while not state.is_terminal:

        await runtime.check_cancelled(run.id)

        ready_nodes = await runtime.get_ready_nodes(
            graph=graph,
            state=state
        )

        if not ready_nodes:

            if state.has_waiting_timer:
                return await runtime.pause_until_timer()

            if state.has_pending_approval:
                return await runtime.pause_for_approval()

            if state.is_stalled:
                return await runtime.fail_deadlock()

            break

        batch = ready_nodes[:runtime.max_concurrency]

        results = await runtime.execute_batch(
            run=run,
            nodes=batch
        )

        for result in results:

            await runtime.persist_result(result)

            await runtime.activate_selected_edges(
                result=result
            )

        state = await runtime.refresh_state(run.id)

    return await runtime.complete_run(run.id)
```

هذا تصميم إرشادي. يجب تنفيذ كل عمليات الانتقال بتعاملات حفظ ذرية وبآلية Leasing تمنع أكثر من Worker من امتلاك العمل نفسه في الوقت نفسه.

## 11.7 Merge Semantics

هذه نقطة يجب تحديدها قبل تنفيذ Merge Node.

هناك ثلاثة أساليب:

- All Active Inputs: انتظار كل المسارات التي تم تفعيلها.
- First Completed: اعتماد أول مدخل يصل.
- All Inputs: انتظار جميع المداخل المحددة.

يجب ألا يكون Join مبنياً على مجرد عدد الأسهم الواصلة.

عند عدم اختيار Branch يجب تعليم Edge غير المختارة باعتبارها `NOT_ACTIVATED` حتى يمكن معرفة متى يصبح Merge جاهزاً.

## 11.8 Parallel Execution

يمكن تشغيل Nodes مستقلة بالتوازي.

لكن يجب احترام:

- Workflow concurrency.
- Project concurrency.
- Global worker capacity.
- Connector rate limits.
- AI provider budgets.
- Database connection capacity.

لا تسمح بتشغيل مئات العمليات دون حدود بسبب وجود Parallel Graph.

---

# 12. Durable Execution وRecovery

المحرك الحالي لديه Run وStepRun وتخزين دائم للنتائج، ويمكن تطويره بدلاً من التخلص منه.

## 12.1 قاعدة أساسية

**Never trust worker memory as the execution source of truth.**

يجب أن تكون قاعدة البيانات هي المرجع.

## 12.2 البيانات المطلوبة

يجب تسجيل:

- Run ID.
- Workflow Version.
- Node ID.
- Node Version.
- Attempt.
- Node Status.
- Resolved Inputs.
- Outputs.
- Error.
- Selected Output Handles.
- Started At.
- Finished At.
- Duration.
- Retry Information.
- Parent/Child Execution IDs.
- Data Lineage.

## 12.3 Execution Events

إضافة جدول Append-Only:

`execution_events`

أمثلة:

```json
{
  "run_id": "run_123",
  "sequence": 12,
  "event_type": "node_succeeded",
  "node_id": "telegram_1",
  "timestamp": "2026-12-06T10:00:00Z",
  "payload": {
    "attempt": 1,
    "selected_outputs": ["success"]
  }
}
```

لا تجعل Event Log بديلاً عن جداول الحالة الحالية.

الجداول المسؤولة عن الحالة يجب أن تظل قابلة للاستعلام بكفاءة، بينما Event Log يقدم تاريخ التغيرات والتدقيق والاستعادة.

## 12.4 Idempotency

كل Node تنفذ تأثيراً خارجياً يجب أن تمتلك مفتاح Idempotency ثابتاً.

مثال:

```python
idempotency_key = (
    f"{run.id}:"
    f"{node.id}:"
    f"{item_id}"
)
```

لا يجوز استخدام رقم محاولة Retry وحده في المفتاح الخاص بالتأثير الخارجي؛ لأن الهدف هو منع تكرار نفس العملية عند إعادة المحاولة.

ملاحظة مهمة: لا يمكن ضمان Exactly Once بصورة عامة عند التعامل مع خدمة خارجية لا توفر Idempotency.

التصميم الصحيح هو At-Least-Once Delivery مع Idempotent Handlers وOutbox وDeduplication.

## 12.5 Delay Node

لا تعتمد على:

```python
await asyncio.sleep(seconds)
```

داخل Worker لتنفيذ انتظار طويل.

يجب حفظ:

```json
{
  "status": "waiting",
  "wake_at": "2026-12-06T12:30:00Z"
}
```

ثم إعادة إدخال Run في Queue عند حلول الموعد.

هذا يمنع استهلاك Worker طوال مدة الانتظار.

## 12.6 Approval Node

عند انتظار الموافقة:

1. حفظ حالة Run.
2. حفظ Node الحالية.
3. حفظ بيانات الموافقة.
4. تحرير Worker.
5. استقبال القرار.
6. استكمال Run من Checkpoint دون إعادة تنفيذ التأثيرات الناجحة.

## 12.7 Cancellation

إيقاف Workflow يجب أن ينتشر إلى المهام التابعة.

لكن إلغاء Coroutine لا يعني بالضرورة إلغاء Request خارجي اكتمل بالفعل.

يجب تسجيل حالة التأثير غير المحسومة، واستخدام Idempotency أو Reconciliation عند الحاجة.

---

# 13. Workflow Versioning وPublish System

يجب الفصل بين Draft وPublished.

التصميم المقترح:

```text
Workflow Definition
        |
        +---- Draft Version
        |        |
        |        +---- Version 8
        |
        +---- Published Version
                 |
                 +---- Version 7
```

## 13.1 تعريف الحقول

يمكن الاحتفاظ بـ `current_version` باعتباره أحدث Revision محفوظ للتوافق، مع إضافة:

- `draft_version`
- `published_version`

ويكون `published_version` هو الإصدار الذي تعتمد عليه Triggers الإنتاجية.

## 13.2 API

```http
POST /workflows/{automation_id}/draft
POST /workflows/{automation_id}/validate
POST /workflows/{automation_id}/publish
GET  /workflows/{automation_id}/draft
GET  /workflows/{automation_id}/published
POST /workflows/{automation_id}/test
```

## 13.3 Publish Process

1. قراءة Draft.
2. التحقق من Graph.
3. التحقق من Credentials.
4. التحقق من Node Versions.
5. التحقق من Permissions.
6. بناء Execution Plan.
7. حفظ Publish Metadata.
8. تحديث Published Version بصورة ذرية.
9. إبقاء كل Runs السابقة مرتبطة بإصداراتها القديمة.

يجب استخدام Optimistic Concurrency حتى لا ينشر مستخدم Revision قديماً بعد أن قام مستخدم آخر بتعديل Workflow.

## 13.4 Migration

عند إضافة `published_version`:

- يتم تعيينه إلى `current_version` للـ Workflows الموجودة إذا كان الإصدار الحالي يمثل الإصدار النشط فعلياً.
- لا يتم تغيير Runs السابقة.
- لا يتم حذف أي Workflow Version.
- تتم مراجعة Automations التي لا تملك Workflow صالحاً.

---

# 14. Connector Integration

المشروع لديه Connector System بالفعل.

يجب استثماره بدلاً من كتابة Telegram أو Email Executor مستقل عن الاتصالات الحالية.

## 14.1 Connector-to-Node Adapter

إنشاء:

`adapters/connector_runtime/node_adapter.py`

وظيفته:

1. استلام Node Configuration.
2. تحديد Connector Package.
3. التحقق من Capability.
4. تحديد Connection.
5. استدعاء Connector Runtime.
6. تحويل النتيجة إلى NodeResult.
7. تحويل الأخطاء إلى حالات موحدة.

## 14.2 مثال Node Definition

```json
{
  "type_id": "telegram.sendMessage",
  "version": 1,
  "category": "communication",
  "name": "Send Telegram Message",
  "capabilities": [
    "message.send"
  ],
  "inputs": {
    "chat_id": {
      "type": "string",
      "required": true
    },
    "message": {
      "type": "string",
      "required": true
    }
  },
  "outputs": {
    "message_id": "string"
  },
  "credential_type": "telegram",
  "executor_key": "connector.telegram.message.send"
}
```

هذه صيغة مقترحة لتسجيل النود، وليست تغييراً مباشراً على Manifest الحالي.

## 14.3 طريقة إضافة Node جديدة

المطور يجب أن ينشئ:

```text
telegram/
|
+-- definition.py
+-- schema.json
+-- executor.py
+-- tests/
```

ثم يقوم بتسجيلها.

لا يحتاج إلى تعديل:

- Graph Compiler.
- Graph Scheduler.
- Workflow Canvas.
- Execution API.

## 14.4 Declarative Integration

للعمليات البسيطة، يمكن بناء تعريفات قائمة على REST Request وSchema وMapping.

أما Trigger وPolling والعمليات المعقدة فتستخدم Programmatic Handler.

---

# 15. التعبير عن البيانات Expression Engine

من أهم خصائص n8n إمكانية استخدام بيانات النود السابقة.

نحتاج نظام Expression آمن وموحد.

## 15.1 مثال

```text
{{trigger.email}}
{{node_1.output.name}}
{{node_2.output.message_id}}
```

## 15.2 Expression Context

```python
context = {

    "trigger": {
        "email": "user@example.com"
    },

    "node_1": {
        "output": {
            "name": "Mohamed"
        }
    }

}
```

## 15.3 المزايا المطلوبة

- Auto Suggestions.
- Node Output Preview.
- Type Awareness.
- Missing Reference Detection.
- Null Handling.
- Default Values.
- Safe Object Traversal.
- Expression Validation.

لا تستخدم `eval()` أو `exec()` لتقييم تعبيرات المستخدم.

يجب بناء Parser محدود النطاق يدعم الوصول إلى البيانات والعمليات المسموح بها فقط.

في المرحلة الأولى لا حاجة إلى إنشاء لغة برمجة كاملة.

---

# 16. API Design

يجب تطوير API مستقلة لتعريف النود والرسم والتنفيذ.

## 16.1 Node Catalog

```http
GET /automation/v2/nodes
GET /automation/v2/nodes/{type_id}
```

تعيد تعريفات النود المتاحة.

## 16.2 Workflow Graph

```http
GET /automation/v2/workflows/{id}/graph
PUT /automation/v2/workflows/{id}/graph
POST /automation/v2/workflows/{id}/validate
POST /automation/v2/workflows/{id}/publish
```

## 16.3 Execution

```http
POST /automation/v2/workflows/{id}/test

GET /automation/v2/runs/{run_id}

GET /automation/v2/runs/{run_id}/nodes

GET /automation/v2/runs/{run_id}/events

POST /automation/v2/runs/{run_id}/cancel

POST /automation/v2/runs/{run_id}/resume
```

يجب حماية جميع هذه المسارات بصلاحيات المشروع والـ Automation Scope.

## 16.4 Graph Request

مثال Pydantic:

```python
from pydantic import BaseModel
from typing import Any

class Position(BaseModel):

    x: float
    y: float

class GraphNodePayload(BaseModel):

    id: str

    type_id: str

    version: int

    position: Position

    parameters: dict[str, Any] = {}

    credential_refs: dict[str, str] = {}

class GraphEdgePayload(BaseModel):

    id: str

    source: str

    source_handle: str

    target: str

    target_handle: str

class WorkflowGraphPayload(BaseModel):

    schema_version: int = 2

    nodes: list[GraphNodePayload]

    edges: list[GraphEdgePayload]

    ui: dict[str, Any] = {}
```

هذا نموذج أولي، ويجب إضافة حدود حجم الرسم، وعدد النود، وعدد الحواف، وقيود الحقول ورفض الحقول غير المعروفة حيثما يلزم.

---

# 17. Execution Visualization

يجب أن تكون تجربة متابعة التنفيذ بمستوى مستقل عن محرر الرسم.

## 17.1 الحالات المرئية

| الحالة | التمثيل |
|---|---|
| Waiting | محايدة |
| Running | مؤشر متحرك |
| Success | نجاح |
| Failed | خطأ |
| Skipped | غير منفذ |
| Waiting Approval | ينتظر موافقة |
| Retry Scheduled | إعادة محاولة |
| Cancelled | تم الإلغاء |

## 17.2 عند الضغط على Node أثناء التنفيذ

تظهر لوحة تشمل:

- Input.
- Output.
- Status.
- Start Time.
- Duration.
- Attempts.
- Error.
- Logs.
- Context References.

يجب عدم إظهار Secrets داخل هذه اللوحة.

## 17.3 Execution Overlay

مثال:

```json
{
  "node_id": "telegram_1",
  "status": "succeeded",
  "duration_ms": 250,
  "attempt": 1,
  "output": {
    "message_id": "12345",
    "status": "sent"
  }
}
```

تربط هذه البيانات بالمحرر من خلال Execution State، لا من خلال تعديل تعريف Graph نفسه.

## 17.4 Live Events

يمكن استخدام SSE في البداية لإرسال أحداث التنفيذ:

```text
event: node_started
data: {"node_id":"telegram_1"}

event: node_succeeded
data: {"node_id":"telegram_1"}

event: run_succeeded
data: {"run_id":"run_123"}
```

يجب أن تكون هناك آلية إعادة اتصال، واسترجاع الأحداث المفقودة من API باستخدام Sequence Number.

---

# 18. Persistence & Database Design

هذه نقطة مهمة لأن المشروع يحتوي على تخزين مستقل لإصدارات Workflow.

## 18.1 الاحتفاظ بالجداول القديمة

لا نحذف:

- workflow_definitions
- workflow_versions
- workflow_steps

بل نضيف دعماً لإصدارات Graph الجديدة.

## 18.2 جداول V2 المقترحة

### workflow_versions

إضافة:

```text
schema_version
```

مع الاحتفاظ بـ `metadata_json` لحفظ بيانات مثل إعدادات المحرر.

### workflow_nodes

```text
id
workflow_version_id
node_id
type_id
node_version
position_x
position_y
parameters_json
credential_refs_json
retry_json
timeout_seconds
order_index
```

الـ Parameters لا يجب أن تتضمن كلمات مرور أو Tokens.

### workflow_edges

```text
id
workflow_version_id
edge_id
source_node_id
source_handle
target_node_id
target_handle
edge_config_json
order_index
```

### execution_events

```text
id
run_id
sequence
event_type
node_id
payload_json
created_at
```

يجب إضافة Unique Constraint مناسب على:

```text
(run_id, sequence)
```

## 18.3 لماذا جداول Nodes وEdges؟

لأنها تسمح بـ:

- حفظ العلاقات بشكل مستقل.
- التحقق من Referential Integrity.
- استخدام IDs مستقرة.
- دعم Multiple Outputs.
- قراءة أجزاء من الرسم.
- توسيع التحليلات لاحقاً.

## 18.4 أين نحفظ Canvas Viewport؟

يمكن إعادة استخدام `workflow_versions.metadata_json` لحفظ:

```json
{
  "ui": {
    "viewport": {
      "x": 0,
      "y": 0,
      "zoom": 1
    }
  }
}
```

أما مواقع كل Node فيتم حفظها مع Node Record.

لا تحفظ React Flow Runtime Objects كاملة في قاعدة البيانات؛ احفظ فقط الـ Contract الخاص بالتطبيق.

## 18.5 Migration Strategy

يجب توفير Alembic Migration جديدة.

الترتيب:

1. إضافة Schema Version.
2. إنشاء جداول Nodes وEdges.
3. إضافة Draft/Published Pointers.
4. تحديث Repositories.
5. اختبار Migration على قاعدة قديمة.
6. التحقق من عدد Records قبل وبعد.
7. اختبار Rollback حيث تسمح طبيعة Migration.
8. الاحتفاظ بنسخة احتياطية.

يجب اختبار SQLite تحديداً لأن المشروع يحتوي على `SqliteDurableQueue`، وعدم افتراض أن جميع قواعد البيانات تطبق Alter Table بالطريقة نفسها.

---

# 19. Legacy Workflow Compatibility

هذه مرحلة إلزامية وليست اختيارية.

لا يجب أن يؤدي المحرر الجديد إلى تدمير البيانات القديمة.

إنشاء:

`application/workflows/legacy_adapter.py`

مسؤوليته تحويل:

```text
WorkflowStep V1
       |
       v
Legacy Workflow Adapter
       |
       v
WorkflowGraph V2
```

قواعد التحويل:

- `next_on_success` يتحول إلى Edge ذات Success Handle.
- `next_on_failure` يتحول إلى Edge ذات Error Handle.
- `branches` تتحول إلى Edges بأسماء Branches.
- `inputs` و`settings` تنتقل إلى Parameters.
- `output_schema` ينتقل إلى تعريف المخرجات.
- المواضع الافتراضية تحدد من خلال Auto Layout.

إذا لم تحتو البيانات القديمة على روابط صريحة:

- يتم فحص ترتيب الخطوات.
- إذا كان التحويل إلى سلسلة متتابعة واضحاً وآمناً، يمكن إنشاء Sequence Graph.
- إذا كان هناك أكثر من تفسير محتمل، لا تخمن المسارات.
- أنشئ Migration Warning واعرض الرسم للمراجعة قبل النشر.

يجب الحفاظ على إصدار Legacy الأصلي دون تغييره.

---

# 20. Security Architecture

الأمان ليس مرحلة تجميلية؛ هو شرط لإطلاق المنصة.

## 20.1 Secrets

لا تحفظ:

- API Keys
- Passwords
- Bot Tokens
- OAuth Tokens

داخل Graph أو Node Parameters.

احفظ Credential Reference فقط.

مثال:

```json
{
  "credential_refs": {
    "telegram": "connection_123"
  }
}
```

ثم يسترجع Backend السر من Secret Store وقت التنفيذ.

يجب تطبيق:

- Least Privilege.
- Credential Scope.
- Secret Masking.
- Audit Events.
- Rotation.
- Revocation.

مرجع:

https://cheatsheetseries.owasp.org/cheatsheets/Secrets_Management_Cheat_Sheet.html

## 20.2 HTTP Request Node وSSRF

هذه من أهم نقاط الأمان.

لا تسمح لـ HTTP Node باستهداف:

- localhost
- Private IP Addresses
- Internal Networks
- Cloud Metadata Endpoints
- غير المسموح من Protocols

يجب التحقق من DNS وIPv4 وIPv6، ومنع Redirects غير الآمنة أو إعادة فحص وجهتها.

لا يكفي فحص النص المكتوب في URL؛ يجب حماية الاتصال الفعلي من DNS Rebinding.

مرجع:

https://cheatsheetseries.owasp.org/cheatsheets/Server_Side_Request_Forgery_Prevention_Cheat_Sheet.html

## 20.3 Connector Isolation

وجود Runner وSupervisor منفصلين في المشروع نقطة بداية جيدة، لكنه لا يثبت وحده أن كل Connector معزول أمنياً.

يجب التأكد من:

- تشغيل كل Connector بهوية منخفضة الصلاحيات.
- عدم الوصول غير المسموح إلى ملفات المضيف.
- حدود CPU وMemory.
- Timeout.
- Network Restrictions.
- عدم مشاركة Credentials بصورة عامة.
- عدم إمكانية استدعاء Connector آخر بصلاحيات غير مصرح بها.

للإضافات البرمجية غير الموثوقة، يجب استخدام عزل عمليات أو Containers مضبوط، وليس مجرد Process منفصل.

## 20.4 Code Node

لا تنشئ Code Node يسمح بتنفيذ Python عشوائي داخل Process الخاص بالـ API أو Worker.

إذا تمت إضافته مستقبلاً، يجب تشغيله في Sandbox محدود الموارد والشبكة والملفات، مع صلاحيات مستقلة وقيود زمنية.

## 20.5 Tenant Isolation

كل عملية يجب أن تتحقق من:

- User.
- Workspace/Project.
- Automation.
- Connection.
- Permission.

لا يجوز أن يتمكن Workflow من استخدام Credential تابع لمشروع آخر بمجرد معرفة ID الخاص به.

---

# 21. Error Handling Matrix

يجب أن تكون معالجة الأخطاء موحدة في Node Runtime.

| الخطأ | التصرف |
|---|---|
| Invalid Parameters | فشل دون Retry |
| Missing Credential | إيقاف التنفيذ |
| Unauthorized | طلب تحديث Credential |
| Rate Limited | Retry بعد Retry-After |
| Network Timeout | Retry حسب السياسة |
| Temporary Server Error | Exponential Backoff |
| Invalid Response | فشل أو Error Branch |
| Policy Denied | منع التنفيذ |
| Approval Required | Pause |
| Worker Crash | Recovery |
| Database Failure | عدم اعتبار النود ناجحة |
| Duplicate Execution | Idempotency Check |
| Workflow Cancelled | Propagate Cancellation |
| Unsupported Node Version | منع Publish |
| Missing Node Handler | فشل واضح |
| Invalid Expression | Validation Error |
| Oversized Payload | Limit Error |
| External Service Unavailable | Retry أو Fail حسب السياسة |

## 21.1 Retry Policy

```python
class RetryConfig:

    max_attempts: int = 3

    initial_delay: float = 1

    multiplier: float = 2

    max_delay: float = 60

    jitter: bool = True
```

القاعدة:

```text
Attempt 1
    |
    X
    |
Wait 1s
    |
Attempt 2
    |
    X
    |
Wait 2s
    |
Attempt 3
    |
    X
    |
Failed
```

يتم تصنيف الأخطاء قبل Retry.

لا يتم إعادة المحاولة بلا نهاية للأخطاء الدائمة مثل Invalid Credentials أو Invalid Configuration أو Policy Denied.

---

# 22. Observability & Monitoring

يجب ربط Peldrun Execution بـ OpenTelemetry.

لكل Run:

Trace واحد.

ولكل Node:

Span مستقل.

ولكل Connector Call:

Child Span.

الحقول الأساسية:

```text
trace_id
run_id
automation_id
workflow_version
node_id
node_type
attempt
duration
status
error_code
```

يجب منع تسجيل Secrets أو بيانات حساسة بشكل مباشر.

استخدام W3C Trace Context يسمح بتمرير سياق التتبع عبر العمليات والخدمات.

مراجع:

https://opentelemetry.io/docs/languages/python/instrumentation/

https://opentelemetry.io/docs/languages/python/propagation/

## Metrics المطلوبة

- Workflow Runs.
- Successful Runs.
- Failed Runs.
- Node Failure Rate.
- Average Node Duration.
- Queue Depth.
- Worker Concurrency.
- Retry Count.
- Connector Error Rate.
- AI Token Usage.
- Execution Recovery Count.

---

# 23. مراحل العمل التنفيذية

هذه هي خريطة التنفيذ المقترحة.

## المرحلة صفر: Engineering Audit & Baseline

### الهدف

تثبيت السلوك الحالي قبل تعديل المحرك.

### الملفات

```text
backend/omweb/automation/tests/
frontend/src/features/automation/
backend/omweb/automation/application/workflows/
backend/omweb/automation/adapters/persistence/
```

### المهام

1. مراجعة جميع Step Types.
2. تحديد كل Executor فعلي.
3. مراجعة Triggers.
4. مراجعة Connector Capabilities.
5. مراجعة Workflow API.
6. تسجيل تنسيقات البيانات الحالية.
7. حصر جميع Tests الموجودة.
8. إضافة Regression Tests.
9. تسجيل حالات البيانات القديمة.
10. توثيق نقاط التوافق.

### المطلوب تسليمه

- Architecture Decision Records.
- Existing Workflow Inventory.
- Legacy Compatibility Contract.
- Test Baseline.
- Migration Checklist.

### شرط الانتقال

لا تبدأ تعديل Graph Runtime قبل أن يكون لديك اختبار يحفظ ويقرأ Workflow قديم دون فقدان البيانات.

---

## المرحلة الأولى: Graph Domain & Persistence

### الهدف

إنشاء نموذج Graph Version 2 في Backend.

### الملفات الجديدة

```text
domain/workflow/
    graph_node.py
    graph_edge.py
    graph_definition.py
    graph_version.py

domain/execution/
    execution_event.py
    execution_checkpoint.py

adapters/persistence/models/
    workflow.py

adapters/persistence/repositories/
    workflow_repo.py

migrations/versions/
    add_graph_v2_schema.py
```

### المهام

1. إنشاء Graph Node Model.
2. إنشاء Graph Edge Model.
3. إضافة Schema Version.
4. إنشاء جداول Nodes وEdges.
5. استخدام Immutable Workflow Versions.
6. توسيع Workflow Repository.
7. إضافة Graph Serialization.
8. حفظ Canvas Position.
9. إضافة Optimistic Locking.
10. اختبار القراءة والكتابة.

### مثال Graph Node Model

```python
from dataclasses import dataclass
from typing import Any

@dataclass(frozen=True)
class WorkflowGraphNode:

    id: str

    type_id: str

    version: int

    position: dict[str, float]

    parameters: dict[str, Any]
```

### مثال Graph Edge

```python
@dataclass(frozen=True)
class WorkflowGraphEdge:

    id: str

    source: str

    source_handle: str

    target: str

    target_handle: str
```

### اختبارات المرحلة

- إنشاء Graph.
- حفظ Graph.
- إعادة القراءة.
- حفظ Node Position.
- حفظ Multiple Edges.
- التعامل مع IDs المكررة.
- اختبار Migration.
- عدم التأثير على Workflow V1.

### شرط الإغلاق

يمكن تخزين Graph V2 واستعادته بنفس محتواه دون فقدان البيانات.

---

## المرحلة الثانية: Node Catalog & Registry

### الهدف

بناء نظام Nodes مركزي ديناميكي.

### الملفات الجديدة

```text
domain/nodes/
    definition.py
    ports.py
    capabilities.py

application/nodes/
    catalog.py
    register.py
    resolve.py
    validate_config.py

ports/
    node_catalog.py

adapters/node_registry/
    static_registry.py
    connector_registry_adapter.py

api/v1/
    nodes.py

tests/unit/
    test_node_registry.py
```

### المهام

1. بناء Node Definition.
2. تعريف Input Schema.
3. تعريف Output Schema.
4. تعريف Ports.
5. تعريف Credential Requirements.
6. تسجيل Node Handlers.
7. تسجيل Built-in Nodes.
8. ربط Connectors.
9. إضافة Node Version.
10. توفير Node Catalog API.

### أول Node Definitions

```text
core.trigger.start
core.condition
core.transform
core.delay
core.end

ai.task

http.request

telegram.sendMessage
email.send
```

### شرط الإغلاق

يمكن إضافة Node جديدة وتسجيلها في Registry، وتظهر في Node Catalog دون تعديل Graph Runtime أو Canvas Components.

---

## المرحلة الثالثة: Visual Workflow Editor

### الهدف

بناء محرر بصري احترافي.

### Dependencies

```bash
npm install @xyflow/react elkjs
```

### الملفات الجديدة

```text
frontend/src/features/automation/editor/

components/
    WorkflowCanvas.tsx
    NodeLibrary.tsx
    NodeShell.tsx
    NodeConfigPanel.tsx
    EditorToolbar.tsx
    ValidationPanel.tsx

components/nodes/
    TriggerNode.tsx
    ActionNode.tsx
    ConditionNode.tsx
    AiNode.tsx
    TransformNode.tsx
    DelayNode.tsx
    EndNode.tsx

registry/
    node-ui-registry.ts

adapters/
    graph-to-react-flow.ts
    react-flow-to-graph.ts

store/
    editor-store.ts

hooks/
    use-workflow-autosave.ts
    use-node-catalog.ts

lib/
    graph-layout.ts
    connection-validation.ts
```

### المهام

1. بناء Canvas.
2. بناء Node Library.
3. البحث عن Node.
4. سحب Node.
5. حذف Node.
6. نسخ Node.
7. إنشاء Edge.
8. إعادة توصيل Edge.
9. Multiple Handles.
10. Selection.
11. Zoom.
12. Pan.
13. MiniMap.
14. Auto Layout.
15. Undo/Redo.
16. Node Settings Panel.
17. Dynamic Forms.
18. Autosave.
19. حفظ Viewport.
20. التعامل مع Unsaved Changes.

### Auto Layout

استعمال ELK.js لترتيب النود بحسب العلاقات والاتجاهات.

لا تجعل Auto Layout يغير Graph Execution Semantics.

إنه يغير المواضع فقط.

### State Management

استعمال Zustand للحالة المحلية:

```typescript
interface EditorState {

  nodes: WorkflowNode[];

  edges: WorkflowEdge[];

  selectedNodeId: string | null;

  dirty: boolean;

  setNodes: (
    nodes: WorkflowNode[]
  ) => void;

  setEdges: (
    edges: WorkflowEdge[]
  ) => void;

  selectNode: (
    id: string | null
  ) => void;

}
```

لا تضع جميع تفاصيل بيانات التنفيذ داخل Editor Store.

### شرط الإغلاق

يستطيع المستخدم بناء Graph وحفظه واستعادته بعد Refresh دون تغيير العلاقات أو المواضع.

---

## المرحلة الرابعة: Graph Compiler & Validation

### الهدف

ضمان أن كل رسم صالح قبل نشره أو تنفيذه.

### الملفات

```text
application/workflows/
    graph_compile.py
    graph_plan.py
    legacy_adapter.py

domain/workflow/
    graph_validation.py

api/v1/
    workflow_graphs.py

tests/unit/
    test_graph_validation.py
```

### المهام

1. Parse.
2. Schema Validation.
3. Node Registry Resolution.
4. Port Validation.
5. Reference Validation.
6. Graph Integrity.
7. Cycle Detection.
8. Reachability.
9. Terminal Path Analysis.
10. Credential Validation.
11. Expression Validation.
12. Execution Plan Generation.
13. Legacy Conversion.

### اختبار أساسي

عند محاولة ربط:

```text
Node A Output: String
Node B Input: Number
```

يجب رفض الاتصال إذا لم يكن هناك Adapter صريح للتحويل.

### شرط الإغلاق

لا يمكن نشر Graph غير صالح حتى لو تم تجاوز Frontend Validation وإرسال Request مباشرة إلى API.

---

## المرحلة الخامسة: Graph Runtime & Execution Scheduler

### الهدف

تطوير محرك التنفيذ الحقيقي.

### الملفات

```text
application/workflows/
    graph_scheduler.py
    graph_execute.py
    graph_resume.py
    graph_retry.py
    graph_cancel.py
    graph_events.py

domain/execution/
    node_state.py
    execution_event.py
    execution_checkpoint.py

ports/
    node_executor.py
    execution_event_repository.py

adapters/persistence/repositories/
    execution_event_repo.py

tests/integration/
    test_graph_runtime.py
    test_execution_recovery.py
```

### المهام

1. بناء Ready Queue.
2. تنفيذ Topological Scheduling.
3. دعم Branch Selection.
4. دعم Success/Error Routes.
5. دعم Parallel Nodes.
6. دعم Merge Semantics.
7. دعم Node Retry.
8. دعم Node Timeout.
9. دعم Delay Checkpoints.
10. دعم Approval Pause.
11. دعم Resume.
12. دعم Cancellation.
13. تسجيل Execution Events.
14. منع التكرار.
15. استعادة التنفيذ بعد Worker Crash.

### شرط الإغلاق

ينفذ Workflow فروعه الصحيحة، ويستكمل التنفيذ بعد إعادة تشغيل Worker دون تكرار التأثيرات الخارجية الناجحة.

---

## المرحلة السادسة: Built-in Nodes & Connectors

### الهدف

ربط Registry بالنظام الحقيقي للاتصالات.

### الملفات الجديدة

```text
builtins/core/
    trigger.py
    condition.py
    transform.py
    delay.py
    merge.py
    end.py

builtins/integrations/
    http/nodes.py
    telegram/nodes.py
    email/nodes.py

adapters/connector_runtime/
    node_adapter.py

tests/integration/
    test_connector_nodes.py
```

### ترتيب التنفيذ

1. Start Trigger.
2. Transform.
3. Condition.
4. Delay.
5. HTTP Request.
6. Telegram.
7. Email.
8. AI Task.
9. Approval.
10. Error Handling.

### شرط الإغلاق

كل Node ظاهرة باعتبارها Supported لها Executor حقيقي واختبارات تغطي نجاحها وفشلها.

---

## المرحلة السابعة: Execution Monitor & Debugger

### الهدف

إظهار حالة التنفيذ في المحرر.

### الملفات الجديدة

```text
frontend/src/features/automation/editor/

components/
    ExecutionPanel.tsx
    ExecutionTimeline.tsx
    DebugPanel.tsx
    NodeOutputViewer.tsx

store/
    execution-store.ts

hooks/
    use-workflow-execution.ts
```

Backend:

```text
api/v1/
    execution_events.py

application/executions/
    execution_inspector.py
```

### المهام

- عرض حالة كل Node.
- عرض مدة التنفيذ.
- عرض Attempts.
- عرض Inputs.
- عرض Outputs.
- عرض Error.
- عرض Logs.
- SSE.
- Reconnection.
- Event Replay.
- Test Node.
- Test Workflow.

### شرط الإغلاق

يمكن للمستخدم معرفة سبب فشل أي Node دون الحاجة إلى قراءة Server Logs مباشرة.

---

## المرحلة الثامنة: Draft / Publish / Scaling

### الهدف

تثبيت دورة حياة Workflow الإنتاجية.

### الملفات

```text
domain/workflow/
    definition.py

application/workflows/
    publish.py

application/automations/
    update.py

api/v1/
    workflow_publish.py

adapters/persistence/models/
    workflow.py

workers/
    run_worker.py
```

### المهام

1. Draft Versions.
2. Published Versions.
3. Publish Validation.
4. Immutable Run Snapshots.
5. Manual Test.
6. Trigger Binding.
7. Scheduled Runs.
8. Concurrency Policies.
9. Queue Recovery.
10. Execution Retention.
11. Worker Health.
12. Deployment Monitoring.

### Scaling

يحتوي المشروع حالياً على `SqliteDurableQueue` وRun Worker، لذلك يجب أولاً اختبار حدوده الفعلية.

عند الحاجة إلى تشغيل عدة Instances على بنية مشتركة:

- إضافة Queue Adapter مناسب.
- اعتماد Durable Shared Queue.
- استخدام Worker Pools.
- حفظ Run ID في Queue بدلاً من تمرير Graph كامل.
- ضبط Worker Concurrency.
- ضبط Database Pool.
- تطبيق Lease Renewal.
- دعم Recovery وDead Letter Handling.

يمكن الاستفادة من نمط n8n Queue Mode، حيث تستقبل العملية الرئيسية الأحداث وتوزع معرفات التنفيذ على Workers عبر وسيط رسائل، بينما تحفظ قاعدة البيانات بيانات التنفيذ.

المرجع:

https://docs.n8n.io/hosting/scaling/queue-mode/

لا أوصي بإضافة Redis أو استبدال Queue الحالية قبل قياس الاحتياج الفعلي؛ لكن يجب أن تسمح Ports وAdapters بذلك دون إعادة كتابة المحرك.

---

## المرحلة التاسعة: Security, Performance & Production Hardening

### الهدف

تجهيز النظام للاستخدام الحقيقي.

### المهام

1. SSRF Protection.
2. Connector Isolation.
3. Credential Scope.
4. Tenant Isolation.
5. Rate Limiting.
6. Retry Flood Protection.
7. Payload Size Limits.
8. Execution Time Limits.
9. Node Resource Limits.
10. Audit Logs.
11. OpenTelemetry.
12. Metrics.
13. Database Indexes.
14. Graph Validation Performance.
15. Frontend Rendering Optimization.
16. Migration Tests.
17. Backup and Restore.
18. Disaster Recovery.
19. Production Smoke Tests.

### شرط الإغلاق

جميع الاختبارات الحرجة والأمنية وRecovery تمر، مع وجود خطة Rollback موثقة.

---

# 24. معالجة الظروف الاستثنائية

يجب اختبار الحالات التالية قبل إطلاق النظام.

## 24.1 مشاكل المحرر

| الحالة | الحل |
|---|---|
| فشل تحميل Graph | Error State مع Retry |
| فشل Autosave | الاحتفاظ بالنسخة المحلية |
| تغيير متزامن | Conflict Resolution |
| Node محذوفة من Registry | Unsupported Node Warning |
| Edge متصل بمخرج غير موجود | Invalid Edge |
| فقدان الإنترنت | Local Draft + Reconnect |
| Duplicate Node ID | رفض الإضافة |
| Graph كبير | Virtualization/Rendering Optimization |
| تغيير Node أثناء Run | عدم تغيير Snapshot الجاري |
| فقدان بيانات Viewport | استعادة Default View |

## 24.2 مشاكل Runtime

| الحالة | الحل |
|---|---|
| Worker توقف | Lease Recovery |
| تكرار Message | Idempotency |
| فشل قاعدة البيانات | Retry على العملية الآمنة |
| Timeout | تصنيف ثم Retry |
| Connector توقف | Timeout + Health Monitoring |
| External API أعاد 429 | Respect Retry-After |
| AI Provider رفض الطلب | Failure Classification |
| Approval لم يصل | Durable Waiting State |
| Delay طويل | Schedule Resume |
| Cancel أثناء تشغيل Node | Cancellation + Reconciliation |
| Merge لم يكتمل | Deadlock Detection |
| Branch غير مختار | Mark Not Activated |
| Run عالق | Recovery Worker |

## 24.3 مشاكل البيانات

- لا تسمح بـ Circular JSON Data.
- لا تسمح بأحجام Payload غير محدودة.
- لا تحفظ Binary Files كبيرة داخل JSON Columns.
- استخدم Object Storage للملفات عند الحاجة.
- استخدم References للبيانات الكبيرة.
- ضع Retention Policy واضحة.
- امنع تسرب بيانات مشروع إلى آخر.
- لا تعتمد على Cache باعتباره مصدر الحالة النهائي.

---

# 25. Node Types Roadmap

يجب تقسيم Node Catalog إلى مراحل.

## Core

```text
Start
End
Set
Transform
Condition
Switch
Filter
Wait
Merge
Loop
Error Handler
```

## Communication

```text
Telegram
Email
Slack
Discord
SMS
```

تضاف الخدمات بناءً على Connector Availability الفعلية.

## Integration

```text
HTTP Request
Webhook
REST API
Database
File Storage
```

## AI

```text
AI Task
AI Agent
LLM
Prompt Template
Structured Output
Classifier
Embeddings
Vector Search
Memory
Tool Call
Human Approval
```

## Advanced

```text
Parallel
Sub-Workflow
Batch
Iterator
Data Mapping
Rate Limiter
Retry
Circuit Breaker
```

لا تعرض Node في Catalog باعتبارها جاهزة إذا كانت مجرد واجهة دون Executor.

---

# 26. Data Execution Model

يجب تحديد طريقة نقل البيانات بين النود.

في المرحلة الأولى، اجعل كل Node تستقبل Input Envelope موحداً.

مثال:

```json
{
  "run_id": "run_123",
  "node_id": "node_2",
  "inputs": {
    "message": "Hello"
  },
  "context": {
    "trigger": {},
    "node_1": {}
  }
}
```

وتعيد:

```json
{
  "output": {
    "message_id": "123"
  },
  "selected_outputs": [
    "success"
  ],
  "metadata": {
    "duration_ms": 120
  }
}
```

في مرحلة لاحقة، أضف Item Lineage لربط كل Output بعناصر Input التي جاءت منها، خصوصاً عند استخدام Batch وMerge وLoop.

هذا مهم حتى يمكن للمستخدم معرفة مصدر البيانات عند ربط Expressions بين النود.

---

# 27. Testing Strategy

لا تعتمد على اختبار تشغيل Workflow واحدة يدوياً.

يجب بناء طبقات Testing.

## Unit Tests

- Node Definition.
- Port Matching.
- Graph Compiler.
- DAG Validation.
- Cycle Detection.
- Expression Parser.
- Condition Evaluator.
- Retry Policy.
- Node Registry.

## Integration Tests

- Workflow Save.
- Workflow Publish.
- Database Persistence.
- Connector Execution.
- Queue Execution.
- Execution Recovery.
- Approval Resume.
- Delay Resume.

## E2E Tests

### Scenario 1

```text
Trigger
   |
Transform
   |
Condition
   |
Telegram
   |
End
```

تحقق من النتيجة الصحيحة.

### Scenario 2

```text
Trigger
   |
Condition
  / \
 T   F
 |   |
Email End
 |
End
```

تحقق من عدم تنفيذ الفرع غير المختار.

### Scenario 3

```text
Trigger
   |
Parallel
 /      \
A        B
 \      /
  Merge
    |
   End
```

تحقق من الانتظار وجمع النتائج بصورة صحيحة.

### Scenario 4

```text
Trigger
   |
HTTP
   |
Telegram
   |
End
```

اجعل HTTP ينجح ثم أعد تشغيل Worker قبل حفظ بقية التنفيذ.

تحقق من عدم تكرار HTTP Side Effect إذا كان قد اكتمل خارجياً.

## Failure Injection Tests

اختبر:

- قتل Worker.
- قطع الاتصال بقاعدة البيانات.
- انقطاع Redis إذا تمت إضافته.
- Connector Timeout.
- External API Rate Limit.
- Expired Credential.
- Duplicate Queue Message.
- Concurrent Publish.
- Concurrent Autosave.

## Performance Tests

قم بقياس:

- 10 Nodes.
- 100 Nodes.
- 500 Nodes.
- 1000 Nodes.
- Graph كثيف الاتصالات.
- Runs متزامنة.
- Outputs كبيرة.

لا تثبت أرقاماً للأداء قبل القياس على بيئة النشر الفعلية.

---

# 28. أهم الملفات التي يجب ألا يتم دمج مسؤولياتها

| الملف أو الجزء | المسؤولية الوحيدة |
|---|---|
| WorkflowCanvas | الرسم |
| NodeUIRegistry | المكونات المرئية |
| NodeCatalog | تعريف النود |
| GraphCompiler | ترجمة الرسم |
| GraphValidator | التحقق |
| GraphScheduler | اختيار النود الجاهزة |
| NodeExecutor | تنفيذ Node |
| ConnectorAdapter | ربط Connector |
| ExecutionEventRepository | حفظ الأحداث |
| WorkflowRepository | حفظ الإصدارات |
| RunWorker | تشغيل Jobs |
| ExecutionInspector | قراءة نتائج التنفيذ |

ممنوع بناء ملف ضخم مثل:

`automation_engine.py`

يحوي تعريف النود والتحقق والتنفيذ والحفظ والـ API والـ Connectors في مكان واحد.

كل مسؤولية يجب أن تكون مستقلة وقابلة للاختبار.

---

# 29. قرارات مهمة لتجنب الأخطاء المعمارية

## القرار الأول

لا تحول كل Step إلى Node بصورة شكلية فقط.

يجب أن يكون هناك Execution Semantics حقيقية لكل Node.

## القرار الثاني

لا تجعل واجهة React Flow ترسل ترتيب التنفيذ.

ترتيب التنفيذ تحدده Graph Scheduler.

## القرار الثالث

لا تخزن Credentials داخل Graph JSON.

استخدم Credential References.

## القرار الرابع

لا تضف Parallel وLoop قبل وجود State Machine واضحة.

## القرار الخامس

لا تجعل كل Node تنفذ SQL أو HTTP أو AI بشكل مستقل خارج البنية المركزية.

استخدم Adapters وPorts وNode Executors.

## القرار السادس

لا تسمح للـ Plugin بإضافة Handler عشوائي داخل Backend الرئيسي.

استخدم Manifest Validation وConnector Runtime Isolation.

## القرار السابع

لا تنفذ Run بالاعتماد على أحدث Workflow تلقائياً.

يجب ربطه بإصدار منشور ومثبت.

## القرار الثامن

لا تستخدم Frontend Validation وحدها.

Backend هو المرجع النهائي.

## القرار التاسع

لا تحاول إدخال Temporal أو Queue جديدة الآن دون قياس الحاجة.

المحرك الموجود يحتوي أساساً قابلاً للتطوير، ويجب أولاً إصلاح منطق Graph وتنفيذه بصورة دائمة.

## القرار العاشر

لا تبدأ بإنشاء عشرات Integrations قبل اكتمال Node Contract.

إذا كان عقد النود سليماً، تصبح إضافة الخدمات المتكاملة عملية متكررة ومنضبطة.

---

# 30. Architecture Decisions مقارنة بالحلول الحديثة

## Frontend

اعتماد React Flow مناسب لأنه يوفر:

- Custom Nodes.
- Multiple Handles.
- Edge Validation.
- Drag and Drop.
- Save and Restore.
- Zoom وPan.
- Custom Edges.

ويعرض المشروع الرسمي Workflow Editor نموذجاً يعتمد React Flow UI وZustand وELKjs.

المراجع:

https://reactflow.dev/ui/templates/workflow-editor

https://reactflow.dev/examples

https://reactflow.dev/examples/interaction/validation

https://reactflow.dev/learn/customization/handles

https://github.com/kieler/elkjs

## Workflow Execution

استفد من:

- Durable Execution في Temporal.
- Event History.
- Checkpointing.
- Retry.
- Recovery.
- Activity Idempotency.

لكن لا حاجة إلى استبدال النظام كله بـ Temporal في أول ترقية.

المرجع:

https://docs.temporal.io/durable-execution

## Node Architecture

استفد من تقسيم n8n بين:

- Declarative Nodes.
- Programmatic Nodes.
- Node Versioning.
- Item Lineage.

المراجع:

https://github.com/n8n-io/n8n-docs/blob/main/docs/connect/create-nodes/plan-your-node/choose-a-node-building-style.md

https://docs.n8n.io/data/data-mapping/data-item-linking/item-linking-node-building/

## Scaling

استفد من نمط Main Process + Queue + Workers المستخدم في n8n.

المرجع:

https://docs.n8n.io/hosting/scaling/queue-mode/

## Security

اعتمد OWASP SSRF Prevention وSecrets Management.

المراجع:

https://cheatsheetseries.owasp.org/cheatsheets/Server_Side_Request_Forgery_Prevention_Cheat_Sheet.html

https://cheatsheetseries.owasp.org/cheatsheets/Secrets_Management_Cheat_Sheet.html

## Observability

اعتمد OpenTelemetry لتتبع Run وNode وConnector Calls.

المراجع:

https://opentelemetry.io/docs/languages/python/instrumentation/

https://opentelemetry.io/docs/languages/python/propagation/

---

# 31. Release Strategy

لا يتم طرح كل التعديلات مرة واحدة.

## Release A — Internal Graph Foundation

- Graph V2.
- Node Registry.
- Compiler.
- Legacy Adapter.
- بدون استبدال المحرر القديم.

## Release B — Visual Editor

- React Flow.
- Node Library.
- Node Configuration.
- Autosave.
- Graph Validation.

يتم تفعيلها Feature Flag.

## Release C — Graph Runtime

- Scheduler.
- Branches.
- Parallel.
- Retry.
- Checkpoints.
- Recovery.

## Release D — Built-in Integrations

- HTTP.
- Telegram.
- Email.
- AI.
- Approval.

## Release E — Production Lifecycle

- Publish.
- Execution Viewer.
- Live Events.
- Queue Scaling.
- Security Hardening.

لا يتم إزالة WorkflowStepEditor القديم قبل:

1. ترحيل البيانات.
2. اختبار Graph Conversion.
3. نجاح تشغيل Workflows القديمة.
4. التأكد من عدم فقدان History.
5. مراقبة النظام بعد التفعيل.

---

# 32. Definition of Done

لن نعتبر الترقية مكتملة لمجرد ظهور Canvas.

المشروع يجب أن يحقق الشروط التالية:

### Visual Editor

- إضافة وحذف النود.
- تعديل الإعدادات.
- توصيل وإعادة توصيل Edges.
- حفظ الرسم.
- استعادة الرسم.
- Undo/Redo.
- Auto Layout.
- Dynamic Forms.

### Node System

- Node Catalog.
- Node Versioning.
- Input/Output Schemas.
- Ports.
- Credentials.
- Node Registration.
- Built-in Executors.
- Connector Integration.

### Graph Engine

- DAG Scheduler.
- Branch Evaluation.
- Parallel Scheduling.
- Merge Semantics.
- Retry.
- Timeout.
- Error Routing.
- Cancellation.
- Checkpointing.
- Recovery.

### Lifecycle

- Draft.
- Published.
- Immutable Versions.
- Test Runs.
- Production Runs.
- Rollback إلى إصدار منشور سابق.

### Observability

- Node Status.
- Inputs/Outputs.
- Logs.
- Execution History.
- Error Details.
- Live Updates.
- Metrics.

### Reliability

- لا توجد ازدواجية غير مقصودة للتأثيرات الخارجية.
- لا توجد Credentials في Graph Data أو Logs.
- لا تضيع الإصدارات القديمة.
- لا يتغير Run قديم بعد تحديث Workflow.
- لا يتم تشغيل Node غير مدعومة.
- لا تتسبب أخطاء Workflow واحدة في إسقاط Worker Loop.
- كل حالة تنفيذ يمكن تفسيرها من البيانات المحفوظة.

---

# 33. الترتيب النهائي للتنفيذ

```text
PHASE 0
Engineering Audit
       |
       v
PHASE 1
Graph Domain + Database + Versioning
       |
       v
PHASE 2
Node Registry + Node Catalog
       |
       v
PHASE 3
Visual Workflow Editor
       |
       v
PHASE 4
Graph Compiler + Validator
       |
       v
PHASE 5
Graph Execution Runtime
       |
       v
PHASE 6
Built-in Nodes + Connectors
       |
       v
PHASE 7
Execution Monitor + Debugger
       |
       v
PHASE 8
Draft + Publish + Scaling
       |
       v
PHASE 9
Security + Performance + Production
       |
       v
       RELEASE
```

## الأولويات غير القابلة للتأجيل

1. Graph Contract موحد.
2. Node Registry.
3. Workflow Versioning.
4. Legacy Compatibility.
5. Graph Scheduler حقيقي.
6. Durable Execution.
7. Credential Security.
8. Node Execution Monitoring.

أما Auto Layout والتصميمات الجمالية والمزايا الثانوية، فيمكن تطويرها بعد ضمان صحة النظام.

---

# 34. التوصية الهندسية النهائية

أوصي بأن تبقى Peldrun Modular Monolith في هذه المرحلة، وأن يتم تطوير النظام الموجود بدلاً من بناء Automation Platform ثانية بجانبه.

المعمارية المستهدفة هي:

**Versioned Workflow Graph + Dynamic Node Registry + Durable DAG Execution + Connector Runtime + Visual React Flow Editor.**

هذا التصميم يوفر فصلاً حقيقياً بين واجهة الرسم ومنطق التنفيذ، ويسمح بإضافة Nodes جديدة باستمرار دون إعادة كتابة المحرك.

والقاعدة الأهم:

**أي Node يراها المستخدم في المحرر يجب أن يكون لها تعريف موحد، ومدخلات ومخرجات واضحة، وصلاحيات معروفة، وExecutor معتمد، واختبارات، وسلوك محدد عند الفشل.**

بهذا الأساس يمكن تطوير Peldrun لتكون منصة أتمتة مستقلة وقابلة للتوسع، وليس مجرد واجهة تشبه n8n.

---

**نهاية المواصفة الهندسية — Peldrun Automation V2**
