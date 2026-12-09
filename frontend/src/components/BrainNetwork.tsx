"use client";

import { motion, useReducedMotion } from "motion/react";

const nodes = [
  { x: 50, y: 15 },
  { x: 26, y: 24 },
  { x: 74, y: 24 },
  { x: 39, y: 38 },
  { x: 61, y: 39 },
  { x: 16, y: 46 },
  { x: 84, y: 46 },
  { x: 29, y: 59 },
  { x: 72, y: 58 },
  { x: 44, y: 52 },
  { x: 50, y: 66 },
  { x: 12, y: 68 },
  { x: 89, y: 68 },
  { x: 32, y: 81 },
  { x: 68, y: 81 },
];

// Connections follow the topology visible in the supplied SVG.
const edges: [number, number][] = [
  [0, 1], [0, 2], [0, 3], [0, 4],
  [1, 3], [1, 5], [2, 4], [2, 6],
  [3, 4], [3, 5], [3, 9], [4, 6], [4, 9],
  [5, 7], [5, 11], [6, 8], [6, 12],
  [7, 9], [7, 10], [7, 11], [8, 9], [8, 10], [8, 12],
  [9, 10], [10, 13], [10, 14],
];

const palette = [
  "#53E8FF", "#A78BFA", "#FB7185", "#FBBF24", "#34D399",
  "#60A5FA", "#E879F9", "#2DD4BF", "#F97316", "#818CF8",
  "#22D3EE", "#C084FC", "#F472B6", "#4ADE80", "#FACC15",
];

type BrainNetworkProps = {
  /** Width of the illustration. Defaults to  min(100%, 560px). */
  width?: number | string;
  /** Optional className for the wrapper. */
  className?: string;
  /** Set false to render the still artwork without animation. */
  animated?: boolean;
};

export default function BrainNetwork({
  width = "min(100%, 560px)",
  className,
  animated = true,
}: BrainNetworkProps) {
  const reduceMotion = useReducedMotion();
  const play = animated && !reduceMotion;

  return (
    <div
      className={className}
      style={{
        width,
        maxWidth: "100%",
        marginInline: "auto",
        aspectRatio: "1 / 1",
        position: "relative",
        overflow: "hidden",
        borderRadius: 24,


      }}
    >
      {/* The original supplied SVG is preserved as the subtle base artwork. */}
      <svg
        viewBox="0 0 100 100"
        role="img"
        aria-label="Animated electronic neural brain network"
        style={{ display: "block", width: "100%", height: "100%" }}
      >
        <defs>
          <filter id="brain-glow" x="-200%" y="-200%" width="500%" height="500%">
            <feGaussianBlur stdDeviation="1.25" result="blur" />
            <feMerge>
              <feMergeNode in="blur" />
              <feMergeNode in="SourceGraphic" />
            </feMerge>
          </filter>
          <radialGradient id="brain-core">
            <stop offset="0%" stopColor="#FFFFFF" />
            <stop offset="45%" stopColor="#eee" />
            <stop offset="100%" stopColor="#ccc" />
          </radialGradient>
        </defs>

        <image
          href="/brain-network.svg"
          x="0"
          y="0"
          width="100"
          height="100"
          preserveAspectRatio="xMidYMid meet"
          opacity="1"
          style={{ filter: "invert(0.3)" }}
        />

        {/* Draw the neural connections in sequence. */}
        {edges.map(([from, to], index) => {
          const a = nodes[from];
          const b = nodes[to];
          const color = palette[index % palette.length];
          return (
            <g key={`edge-${from}-${to}`}>
              <motion.path
                d={`M ${a.x} ${a.y} L ${b.x} ${b.y}`}
                stroke={color}
                strokeWidth="0.48"
                strokeLinecap="round"
                filter="url(#brain-glow)"
                initial={play ? { pathLength: 0, opacity: 0.12 } : false}
                animate={play ? { pathLength: 1, opacity: [0.35, 0.85, 0.45] } : { pathLength: 1, opacity: 0.65 }}
                transition={
                  play
                    ? {
                        pathLength: { duration: 1.15, delay: 0.9 + index * 0.075, ease: "easeInOut" },
                        opacity: { duration: 2.8, delay: 1.8 + index * 0.045, repeat: Infinity, ease: "easeInOut" },
                      }
                    : { duration: 0 }
                }
              />
              {play && (
                <motion.circle
                  r="0.62"
                  fill="#FFFFFF"
                  filter="url(#brain-glow)"
                  initial={{ cx: a.x, cy: a.y, opacity: 0 }}
                  animate={{ cx: [a.x, b.x], cy: [a.y, b.y], opacity: [0, 1, 0] }}
                  transition={{
                    duration: 1.7 + (index % 4) * 0.25,
                    delay: 2.1 + index * 0.19,
                    repeat: Infinity,
                    repeatDelay: 1.1 + (index % 3) * 0.35,
                    ease: "easeInOut",
                  }}
                />
              )}
            </g>
          );
        })}

        {/* Nodes wake up one after another, then keep pulsing. */}
        {nodes.map((node, index) => {
          const color = palette[index % palette.length];
          return (
            <g key={`node-${index}`}>
              <motion.circle
                cx={node.x}
                cy={node.y}
                r="2.15"
                fill={color}
                opacity="0.16"
                filter="url(#brain-glow)"
                animate={
                  play
                    ? { r: [1.7, 3.2, 1.9], opacity: [0.18, 0.55, 0.2] }
                    : { r: 2.1, opacity: 0.22 }
                }
                transition={
                  play
                    ? {
                        duration: 2.2 + (index % 4) * 0.35,
                        delay: 0.25 + index * 0.16,
                        repeat: Infinity,
                        ease: "easeInOut",
                      }
                    : { duration: 0 }
                }
              />
              <motion.circle
                cx={node.x}
                cy={node.y}
                r="1.05"
                fill="url(#brain-core)"
                stroke={color}
                strokeWidth="0.55"
                filter="url(#brain-glow)"
                initial={play ? { scale: 0.35, opacity: 0.2 } : false}
                animate={
                  play
                    ? { scale: [0.75, 1.25, 0.85], opacity: [0.55, 1, 0.7] }
                    : { scale: 1, opacity: 1 }
                }
                transition={
                  play
                    ? {
                        duration: 1.8 + (index % 3) * 0.3,
                        delay: 0.2 + index * 0.17,
                        repeat: Infinity,
                        ease: "easeInOut",
                      }
                    : { duration: 0 }
                }
                style={{ transformBox: "fill-box", transformOrigin: "center" }}
              />
            </g>
          );
        })}
      </svg>

      <div
        aria-hidden="true"
        style={{
          position: "absolute",
          inset: "auto 0 50%",
          textAlign: "center",
          color: "rgba(0, 0, 0, .62)",
          font: "500 10px/1.2 ui-sans-serif, system-ui, sans-serif",
          letterSpacing: ".28em",
          textTransform: "uppercase",
          pointerEvents: "none",
        }}
      >
       PELDRUN
      </div>
    </div>
  );
}
