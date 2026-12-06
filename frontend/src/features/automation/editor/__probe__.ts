import { graphToReactFlow } from "./adapters/graph-to-react-flow";
import { reactFlowToGraph } from "./adapters/react-flow-to-graph";

const original = {
  schema_version: 2,
  nodes: [{
    id: "n1",
    type_id: "core.condition",
    version: 1,
    position: { x: 100, y: 200 },
    parameters: { field: "{{trigger.status}}", operator: "equals" },
    credential_refs: { telegram: "conn_abc" },
    retry: null,
    timeout_seconds: 30,
    disabled: false,
  }],
  edges: [{
    id: "e1",
    source: "n1",
    source_handle: "true",
    target: "n2",
    target_handle: "input",
    label: "",
  }],
  ui: {},
};

const rf = graphToReactFlow(original);
const back = reactFlowToGraph(rf.nodes, rf.edges, original.ui);

console.log(JSON.stringify(back) === JSON.stringify(original)); // true
