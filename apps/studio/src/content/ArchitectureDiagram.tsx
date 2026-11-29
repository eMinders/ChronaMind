import {
  ARCHITECTURE_NODES,
  type ArchitectureNode,
  type ArchitectureNodeId,
} from "./evidence";

function getNode(id: ArchitectureNodeId): ArchitectureNode {
  const found = ARCHITECTURE_NODES.find((node) => node.id === id);
  if (!found) {
    throw new Error(`Missing architecture node: ${id}`);
  }
  return found;
}

function statusPillLabel(node: ArchitectureNode): string {
  return node.wave ? `${node.status}, ${node.wave}` : node.status;
}

export function ArchitectureDiagram() {
  const fastapi = getNode("fastapi-agent");
  const pdt = getNode("personal-digital-twin");
  const tierB = getNode("tier-b-cognition");
  const host = getNode("engine-host");
  const tierA = getNode("tier-a-substrate");
  const postgres = getNode("postgresql");

  return (
    <svg
      role="img"
      aria-labelledby="arch-diagram-title arch-diagram-desc"
      viewBox="0 0 820 500"
      className="h-auto w-full"
    >
      <title id="arch-diagram-title">
        ChronaMind architecture showing implemented layers and planned W5 and W7
        components
      </title>
      <desc id="arch-diagram-desc">
        Tier C has the implemented FastAPI and LangGraph agent and the planned
        Personal Digital Twin drawn with a dashed border. Tier B cognition is
        drawn with a dashed border and labelled Planned. Both call the
        implemented Engine host over POST /v1/call, which dispatches to Tier A
        memory substrate backed by PostgreSQL 16 with row-level security.
      </desc>

      <defs>
        <marker
          id="arch-arrow-solid"
          viewBox="0 0 10 10"
          refX="8"
          refY="5"
          markerWidth="6"
          markerHeight="6"
          orient="auto-start-reverse"
        >
          <path d="M 0 1 L 10 5 L 0 9 z" fill="#334155" />
        </marker>
        <marker
          id="arch-arrow-dashed"
          viewBox="0 0 10 10"
          refX="8"
          refY="5"
          markerWidth="6"
          markerHeight="6"
          orient="auto-start-reverse"
        >
          <path d="M 0 1 L 10 5 L 0 9 z" fill="#b45309" />
        </marker>
      </defs>

      {/* Legend bar */}
      <g fontFamily="system-ui, -apple-system, sans-serif" fontSize="11">
        <rect
          x="20"
          y="12"
          width="18"
          height="12"
          rx="3"
          fill="#ffffff"
          stroke="#0f172a"
          strokeWidth="1.5"
        />
        <text x="45" y="22" fill="#0f172a" fontWeight="600">
          Implemented
        </text>

        <rect
          x="140"
          y="12"
          width="18"
          height="12"
          rx="3"
          fill="#fffbeb"
          stroke="#b45309"
          strokeWidth="1.75"
          strokeDasharray="4 2"
        />
        <text x="165" y="22" fill="#92400e" fontWeight="600">
          Planned
        </text>

        <text x="800" y="22" textAnchor="end" fill="#64748b">
          Source: SHOWCASE.md §4
        </text>
      </g>

      {/* Tier C container */}
      <g fontFamily="system-ui, -apple-system, sans-serif">
        <rect
          x="20"
          y="38"
          width="780"
          height="104"
          rx="10"
          fill="#f8fafc"
          stroke="#cbd5e1"
          strokeWidth="1"
        />
        <text
          x="36"
          y="58"
          fontSize="11"
          fontWeight="600"
          fill="#475569"
          letterSpacing="0.02em"
        >
          TIER C: APPLICATIONS
        </text>

        {/* FastAPI + LangGraph agent */}
        <g data-node={fastapi.id} data-status={fastapi.status}>
          <rect
            x="36"
            y="68"
            width="360"
            height="60"
            rx="8"
            fill="#ffffff"
            stroke="#0f172a"
            strokeWidth="1.5"
          />
          <text x="50" y="92" fontSize="13.5" fontWeight="600" fill="#0f172a">
            {fastapi.label}
          </text>
          <text x="50" y="112" fontSize="11.5" fill="#475569">
            {fastapi.detail}
          </text>
          <rect
            x="300"
            y="77"
            width="84"
            height="20"
            rx="4"
            fill="#ecfdf5"
            stroke="#a7f3d0"
            strokeWidth="1"
          />
          <text
            x="342"
            y="91"
            textAnchor="middle"
            fontSize="10.5"
            fontWeight="600"
            fill="#065f46"
          >
            {statusPillLabel(fastapi)}
          </text>
        </g>

        {/* Personal Digital Twin (Planned, dashed) */}
        <g data-node={pdt.id} data-status={pdt.status}>
          <rect
            x="424"
            y="68"
            width="360"
            height="60"
            rx="8"
            fill="#fffbeb"
            stroke="#b45309"
            strokeWidth="1.75"
            strokeDasharray="6 4"
          />
          <text x="438" y="92" fontSize="13.5" fontWeight="600" fill="#78350f">
            {pdt.label}
          </text>
          <text x="438" y="112" fontSize="11.5" fill="#92400e">
            {pdt.detail}
          </text>
          <rect
            x="686"
            y="77"
            width="86"
            height="20"
            rx="4"
            fill="#fef3c7"
            stroke="#f59e0b"
            strokeWidth="1"
          />
          <text
            x="729"
            y="91"
            textAnchor="middle"
            fontSize="10.5"
            fontWeight="600"
            fill="#92400e"
          >
            {statusPillLabel(pdt)}
          </text>
        </g>
      </g>

      {/* Tier B cognition (Planned, dashed) */}
      <g
        data-node={tierB.id}
        data-status={tierB.status}
        fontFamily="system-ui, -apple-system, sans-serif"
      >
        <rect
          x="160"
          y="168"
          width="500"
          height="64"
          rx="8"
          fill="#fffbeb"
          stroke="#b45309"
          strokeWidth="1.75"
          strokeDasharray="6 4"
        />
        <text x="176" y="193" fontSize="13.5" fontWeight="600" fill="#78350f">
          {tierB.label}
        </text>
        <text x="176" y="214" fontSize="11.5" fill="#92400e">
          {tierB.detail}
        </text>
        <rect
          x="562"
          y="177"
          width="86"
          height="20"
          rx="4"
          fill="#fef3c7"
          stroke="#f59e0b"
          strokeWidth="1"
        />
        <text
          x="605"
          y="191"
          textAnchor="middle"
          fontSize="10.5"
          fontWeight="600"
          fill="#92400e"
        >
          {statusPillLabel(tierB)}
        </text>
      </g>

      {/* Engine host */}
      <g
        data-node={host.id}
        data-status={host.status}
        fontFamily="system-ui, -apple-system, sans-serif"
      >
        <rect
          x="160"
          y="260"
          width="500"
          height="56"
          rx="8"
          fill="#f1f5f9"
          stroke="#0f172a"
          strokeWidth="1.5"
        />
        <text x="176" y="284" fontSize="13.5" fontWeight="600" fill="#0f172a">
          {host.label}
        </text>
        <text x="176" y="303" fontSize="11.5" fill="#475569">
          {host.detail}
        </text>
        <rect
          x="564"
          y="269"
          width="84"
          height="20"
          rx="4"
          fill="#ecfdf5"
          stroke="#a7f3d0"
          strokeWidth="1"
        />
        <text
          x="606"
          y="283"
          textAnchor="middle"
          fontSize="10.5"
          fontWeight="600"
          fill="#065f46"
        >
          {statusPillLabel(host)}
        </text>
      </g>

      {/* Tier A memory substrate */}
      <g
        data-node={tierA.id}
        data-status={tierA.status}
        fontFamily="system-ui, -apple-system, sans-serif"
      >
        <rect
          x="20"
          y="344"
          width="780"
          height="64"
          rx="8"
          fill="#ffffff"
          stroke="#0f172a"
          strokeWidth="1.5"
        />
        <text x="36" y="369" fontSize="13.5" fontWeight="600" fill="#0f172a">
          {tierA.tier}: {tierA.label}
        </text>
        <text x="36" y="390" fontSize="11.5" fill="#475569">
          {tierA.detail}
        </text>
        <rect
          x="702"
          y="353"
          width="84"
          height="20"
          rx="4"
          fill="#ecfdf5"
          stroke="#a7f3d0"
          strokeWidth="1"
        />
        <text
          x="744"
          y="367"
          textAnchor="middle"
          fontSize="10.5"
          fontWeight="600"
          fill="#065f46"
        >
          {statusPillLabel(tierA)}
        </text>
      </g>

      {/* PostgreSQL storage */}
      <g
        data-node={postgres.id}
        data-status={postgres.status}
        fontFamily="system-ui, -apple-system, sans-serif"
      >
        <rect
          x="160"
          y="436"
          width="500"
          height="54"
          rx="8"
          fill="#ecfdf5"
          stroke="#0f172a"
          strokeWidth="1.5"
        />
        <text x="176" y="460" fontSize="13.5" fontWeight="600" fill="#0f172a">
          {postgres.label}
        </text>
        <text x="176" y="479" fontSize="11.5" fill="#334155">
          {postgres.detail}
        </text>
        <rect
          x="564"
          y="445"
          width="84"
          height="20"
          rx="4"
          fill="#ffffff"
          stroke="#a7f3d0"
          strokeWidth="1"
        />
        <text
          x="606"
          y="459"
          textAnchor="middle"
          fontSize="10.5"
          fontWeight="600"
          fill="#065f46"
        >
          {statusPillLabel(postgres)}
        </text>
      </g>

      {/* Arrows */}
      <g fill="none" strokeWidth="1.5">
        {/* FastAPI agent -> Engine host */}
        <path
          d="M 96 128 L 96 288 L 154 288"
          stroke="#334155"
          markerEnd="url(#arch-arrow-solid)"
        />
        {/* Personal Digital Twin -> Engine host (dashed) */}
        <path
          d="M 724 128 L 724 288 L 666 288"
          stroke="#b45309"
          strokeDasharray="6 4"
          markerEnd="url(#arch-arrow-dashed)"
        />
        {/* Tier B cognition -> Engine host (dashed) */}
        <path
          d="M 410 232 L 410 254"
          stroke="#b45309"
          strokeDasharray="6 4"
          markerEnd="url(#arch-arrow-dashed)"
        />
        {/* Engine host -> Tier A */}
        <path
          d="M 410 316 L 410 338"
          stroke="#334155"
          markerEnd="url(#arch-arrow-solid)"
        />
        {/* Tier A -> PostgreSQL */}
        <path
          d="M 410 408 L 410 430"
          stroke="#334155"
          markerEnd="url(#arch-arrow-solid)"
        />
      </g>
    </svg>
  );
}
