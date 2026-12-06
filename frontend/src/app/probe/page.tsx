// frontend/src/app/__probe__/page.tsx

"use client";

import { useEffect } from "react";
import { graphToReactFlow } from "@/features/automation/editor/adapters/graph-to-react-flow";
import { reactFlowToGraph } from "@/features/automation/editor/adapters/react-flow-to-graph";

export default function ProbePage() {
  useEffect(() => {
    const original = {
      schema_version: 2,
      nodes: [
        {
          id: "n1",
          type_id: "core.condition",
          version: 1,
          position: { x: 100, y: 200 },
          parameters: { field: "{{trigger.status}}", operator: "equals", value: "approved" },
          credential_refs: { telegram: "conn_abc" },
          retry: null,
          timeout_seconds: 30,
          disabled: false,
        },
      ],
      edges: [
        {
          id: "e1",
          source: "n1",
          source_handle: "true",
          target: "n2",
          target_handle: "input",
          label: "",
        },
      ],
      ui: {},
    };

    const rf = graphToReactFlow(original);
    const back = reactFlowToGraph(rf.nodes, rf.edges, original.ui);
    const match = JSON.stringify(back) === JSON.stringify(original);

    console.log("Roundtrip match:", match);
    if (!match) {
      console.log("Original:", JSON.stringify(original, null, 2));
      console.log("Roundtrip:", JSON.stringify(back, null, 2));
    }
  }, []);

  return <div className="p-8 text-sm">Check browser console (F12)</div>;
}
