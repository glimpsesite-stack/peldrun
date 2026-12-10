// frontend/src/app/automations/events/page.tsx

"use client";

/**
 * Inbox events list with Analytics and Advanced Filtering.
 *
 * Features:
 *  - Tab 1: Analytics (KPIs, Charts via Recharts).
 *  - Tab 2: Events List (Advanced filters, Grouping, Replay).
 *  - Motion animations for tab transitions and list expansion.
 */

import { useState, useMemo } from "react";
import Link from "next/link";
import {
  Inbox,
  RotateCw,
  Filter,
  ChevronRight,
  RefreshCw,
  Search,
  BarChart3,
  List,
  ChevronDown,
  ChevronUp,
  Activity,
  CheckCircle2,
  XCircle,
  Plug,
} from "lucide-react";
import { motion, AnimatePresence } from "motion/react";
import {
  AreaChart,
  Area,
  XAxis,
  YAxis,
  CartesianGrid,
  Tooltip,
  ResponsiveContainer,
  PieChart,
  Pie,
  Cell,
  BarChart,
  Bar,
} from "recharts";

import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { Badge } from "@/components/ui/badge";
import { showToast } from "@/components/ui/ToastNotification";
import { useEvents, useReplayEvent, useConnections } from "@/features/automation/api/hooks";
import { EventPreview } from "@/features/automation/components/EventPreview";
import { formatRelativeTime, truncateId } from "@/features/automation/lib/format";

// Infer the event type from the hooks usage to avoid importing the giant schema
type EventItem = {
  event_id: string;
  status: string;
  event_type: string;
  attempt: number;
  max_attempts: number;
  error: Record<string, unknown> | null;
  connection_id: string;
  created_at: string;
  processed_at: string | null;
  payload: Record<string, unknown>;
};

type TabType = "analytics" | "list";
type GroupingType = "none" | "connection" | "event_type" | "sender";

const VARIANT: Record<string, "success" | "warning" | "danger" | "neutral" | "running"> = {
  pending: "neutral",
  processing: "running",
  done: "success",
  dead: "danger",
};

const STATUS_LABEL: Record<string, string> = {
  pending: "Pending",
  processing: "Processing",
  done: "Done",
  dead: "Dead",
};

const COLORS = ["#10b981", "#ef4444", "#f59e0b", "#6b7280"]; // Green, Red, Amber, Gray

export default function EventsPage() {
  const [activeTab, setActiveTab] = useState<TabType>("analytics");
  const [isRefreshing, setIsRefreshing] = useState(false);

  // `limit` must not exceed the backend-imposed cap (100). The
  // original page used the same value; analytics therefore operate
  // on the most recent 100 events, which is the correct trade-off
  // between freshness and correctness given the current API.
  const { data, isLoading, error, refetch } = useEvents(
    { status: "all", limit: 100 },
    { refetchInterval: 5000 }
  );

  // Fetch connections to map IDs to human-readable names
  const { data: connectionsData } = useConnections({});

  const connectionNameMap = useMemo(() => {
    const map: Record<string, string> = {};
    connectionsData?.items?.forEach((c) => {
      map[c.connection_id] = c.name || c.connection_id;
    });
    return map;
  }, [connectionsData]);

  const items: EventItem[] = (data?.items as EventItem[]) ?? [];

  const handleManualRefresh = async () => {
    setIsRefreshing(true);
    try {
      await refetch();
    } finally {
      setIsRefreshing(false);
    }
  };

  return (
    <div className="container mx-auto px-4 py-8 max-w-7xl">
      {/* Header */}
      <div className="mb-6 flex items-start justify-between gap-3 flex-wrap">
        <div>
          <h1 className="text-2xl font-bold flex items-center gap-2">
            <Inbox className="text-primary" size={22} />
            Inbox
          </h1>
          <p className="text-muted-foreground text-sm mt-1">
            Monitor incoming events, analyze trends, and troubleshoot failures.
          </p>
        </div>
        <Button
          size="sm"
          variant="outline"
          onClick={handleManualRefresh}
          disabled={isRefreshing}
          className="gap-1.5"
        >
          <RefreshCw size={12} className={isRefreshing ? "animate-spin" : ""} />
          {isRefreshing ? "Refreshing…" : "Refresh"}
        </Button>
      </div>

      {/* Tabs */}
      <div className="flex items-center gap-1 mb-6 border-b border-border pb-px">
        <TabButton
          active={activeTab === "analytics"}
          onClick={() => setActiveTab("analytics")}
          icon={<BarChart3 size={14} />}
          label="Analytics"
        />
        <TabButton
          active={activeTab === "list"}
          onClick={() => setActiveTab("list")}
          icon={<List size={14} />}
          label="Events List"
        />
      </div>

      {/* Content */}
      {isLoading && items.length === 0 ? (
        <div className="space-y-4">
          <div className="grid grid-cols-1 md:grid-cols-4 gap-4">
            {Array.from({ length: 4 }).map((_, i) => (
              <Skeleton key={i} className="h-28 w-full" />
            ))}
          </div>
          <Skeleton className="h-96 w-full" />
        </div>
      ) : error ? (
        <div className="p-4 bg-destructive/10 border border-destructive/30 rounded-lg text-sm">
          <strong className="text-destructive">Failed to load events.</strong>
          <p className="text-muted-foreground mt-1">
            {error instanceof Error ? error.message : "Unknown error"}
          </p>
          <Button size="sm" variant="outline" onClick={() => refetch()} className="mt-2">
            Retry
          </Button>
        </div>
      ) : (
        <AnimatePresence mode="wait">
          <motion.div
            key={activeTab}
            initial={{ opacity: 0, y: 10 }}
            animate={{ opacity: 1, y: 0 }}
            exit={{ opacity: 0, y: -10 }}
            transition={{ duration: 0.2 }}
          >
            {activeTab === "analytics" ? (
              <AnalyticsTab events={items} />
            ) : (
              <EventsListTab events={items} connectionNameMap={connectionNameMap} />
            )}
          </motion.div>
        </AnimatePresence>
      )}
    </div>
  );
}

// ---------------------------------------------------------------------------
// Components
// ---------------------------------------------------------------------------

function TabButton({
  active,
  onClick,
  icon,
  label,
}: {
  active: boolean;
  onClick: () => void;
  icon: React.ReactNode;
  label: string;
}) {
  return (
    <button
      onClick={onClick}
      className={`relative flex items-center gap-2 px-4 py-2 text-sm font-medium transition-colors ${
        active ? "text-primary" : "text-muted-foreground hover:text-foreground"
      }`}
    >
      {icon}
      {label}
      {active && (
        <motion.div
          layoutId="activeTab"
          className="absolute bottom-0 left-0 right-0 h-0.5 bg-primary"
          initial={false}
        />
      )}
    </button>
  );
}

// ---------------------------------------------------------------------------
// Analytics Tab
// ---------------------------------------------------------------------------

function AnalyticsTab({ events }: { events: EventItem[] }) {
  const stats = useMemo(() => {
    const total = events.length;
    const success = events.filter((e) => e.status === "done").length;
    const failed = events.filter((e) => e.status === "dead").length;
    const connections = new Set(events.map((e) => e.connection_id)).size;

    // Time series data (last 7 days)
    const timeData: Record<string, number> = {};
    const now = new Date();
    for (let i = 6; i >= 0; i--) {
      const d = new Date(now);
      d.setDate(d.getDate() - i);
      timeData[d.toISOString().split("T")[0]] = 0;
    }
    events.forEach((e) => {
      const day = new Date(e.created_at).toISOString().split("T")[0];
      if (timeData[day] !== undefined) timeData[day]++;
    });
    const chartTimeData = Object.entries(timeData).map(([date, count]) => ({
      date: date.slice(5), // MM-DD
      count,
    }));

    // Status data
    const statusData = [
      { name: "Done", value: success },
      { name: "Dead", value: failed },
      { name: "Pending/Processing", value: total - success - failed },
    ].filter((d) => d.value > 0);

    // Top Event Types
    const typeCounts: Record<string, number> = {};
    events.forEach((e) => {
      typeCounts[e.event_type] = (typeCounts[e.event_type] || 0) + 1;
    });
    const topTypes = Object.entries(typeCounts)
      .map(([name, count]) => ({ name, count }))
      .sort((a, b) => b.count - a.count)
      .slice(0, 5);

    return { total, success, failed, connections, chartTimeData, statusData, topTypes };
  }, [events]);

  return (
    <div className="space-y-6">
      {/* KPIs */}
      <div className="grid grid-cols-1 md:grid-cols-4 gap-4">
        <KpiCard title="Total Events" value={stats.total} icon={<Activity size={16} className="text-blue-500" />} />
        <KpiCard title="Successful" value={stats.success} icon={<CheckCircle2 size={16} className="text-emerald-500" />} />
        <KpiCard title="Failed" value={stats.failed} icon={<XCircle size={16} className="text-red-500" />} />
        <KpiCard title="Active Connections" value={stats.connections} icon={<Plug size={16} className="text-purple-500" />} />
      </div>

      {/* Charts */}
      <div className="grid grid-cols-1 lg:grid-cols-3 gap-4">
        {/* Trend */}
        <div className="lg:col-span-2 border border-card shadow-sm rounded-md p-4 bg-card">
          <h3 className="text-sm font-semibold mb-4">Events (Last 7 Days)</h3>
          <div className="h-64">
            <ResponsiveContainer width="100%" height="100%">
              <AreaChart data={stats.chartTimeData}>
                <defs>
                  <linearGradient id="colorCount" x1="0" y1="0" x2="0" y2="1">
                    <stop offset="5%" stopColor="#3b82f6" stopOpacity={0.3} />
                    <stop offset="95%" stopColor="#3b82f6" stopOpacity={0} />
                  </linearGradient>
                </defs>
                <CartesianGrid strokeDasharray="3 3" vertical={false} stroke="#e5e7eb" />
                <XAxis dataKey="date" tick={{ fontSize: 12 }} tickLine={false} axisLine={false} />
                <YAxis tick={{ fontSize: 12 }} tickLine={false} axisLine={false} allowDecimals={false} />
                <Tooltip contentStyle={{ fontSize: "12px", borderRadius: "6px" }} />
                <Area type="monotone" dataKey="count" stroke="#3b82f6" fillOpacity={1} fill="url(#colorCount)" />
              </AreaChart>
            </ResponsiveContainer>
          </div>
        </div>

        {/* Status Pie */}
        <div className="border border-card shadow-sm rounded-md p-4 bg-card">
          <h3 className="text-sm font-semibold mb-4">Status Distribution</h3>
          <div className="h-64">
            <ResponsiveContainer width="100%" height="100%">
              <PieChart>
                <Pie
                  data={stats.statusData}
                  cx="50%"
                  cy="50%"
                  innerRadius={60}
                  outerRadius={80}
                  paddingAngle={5}
                  dataKey="value"
                >
                  {stats.statusData.map((_, index) => (
                    <Cell key={`cell-${index}`} fill={COLORS[index % COLORS.length]} />
                  ))}
                </Pie>
                <Tooltip contentStyle={{ fontSize: "12px", borderRadius: "6px" }} />
              </PieChart>
            </ResponsiveContainer>
          </div>
        </div>

        {/* Top Types */}
        <div className="lg:col-span-3 border border-card shadow-sm rounded-lg p-4 bg-card">
          <h3 className="text-sm font-semibold mb-4">Top Event Types</h3>
          <div className="h-64">
            <ResponsiveContainer width="100%" height="100%">
              <BarChart data={stats.topTypes} layout="vertical" margin={{ left: 20 }}>
                <CartesianGrid strokeDasharray="3 3" horizontal={false} stroke="#e5e7eb" />
                <XAxis type="number" tick={{ fontSize: 12 }} tickLine={false} axisLine={false} allowDecimals={false} />
                <YAxis dataKey="name" type="category" tick={{ fontSize: 12 }} tickLine={false} axisLine={false} width={120} />
                <Tooltip contentStyle={{ fontSize: "12px", borderRadius: "6px" }} />
                <Bar dataKey="count" fill="#8b5cf6" radius={[0, 4, 4, 0]} />
              </BarChart>
            </ResponsiveContainer>
          </div>
        </div>
      </div>
    </div>
  );
}

function KpiCard({ title, value, icon }: { title: string; value: number; icon: React.ReactNode }) {
  return (
    <div className="border border-card rounded-sm p-4 bg-card flex flex-col gap-2 shadow-sm">
      <div className="flex items-center gap-2 text-muted-foreground text-sm font-medium">
        {icon}
        {title}
      </div>
      <div className="text-3xl font-bold">{value.toLocaleString()}</div>
    </div>
  );
}

// ---------------------------------------------------------------------------
// Events List Tab
// ---------------------------------------------------------------------------

function EventsListTab({
  events,
  connectionNameMap
}: {
  events: EventItem[];
  connectionNameMap: Record<string, string>;
}) {
  const replay = useReplayEvent();

  // Filters State
  const [search, setSearch] = useState("");
  const [status, setStatus] = useState("all");
  const [dateFrom, setDateFrom] = useState("");
  const [dateTo, setDateTo] = useState("");
  const [connection, setConnection] = useState("all");
  const [grouping, setGrouping] = useState<GroupingType>("none");

  // Extract unique connections for the filter dropdown
  const uniqueConnections = useMemo(() => {
    return Array.from(new Set(events.map((e) => e.connection_id))).filter(Boolean);
  }, [events]);

  // Filtering Logic
  const filteredEvents = useMemo(() => {
    return events.filter((ev) => {
      // Search
      if (search) {
        const q = search.toLowerCase();
        const matchesSearch =
          ev.event_type.toLowerCase().includes(q) ||
          ev.event_id.toLowerCase().includes(q) ||
          ev.connection_id.toLowerCase().includes(q) ||
          JSON.stringify(ev.payload).toLowerCase().includes(q);
        if (!matchesSearch) return false;
      }
      // Status
      if (status !== "all" && ev.status !== status) return false;
      // Connection
      if (connection !== "all" && ev.connection_id !== connection) return false;
      // Date Range
      const evDate = new Date(ev.created_at).getTime();
      if (dateFrom && evDate < new Date(dateFrom).getTime()) return false;
      if (dateTo) {
        const to = new Date(dateTo);
        to.setHours(23, 59, 59, 999);
        if (evDate > to.getTime()) return false;
      }
      return true;
    });
  }, [events, search, status, connection, dateFrom, dateTo]);

  // Grouping Logic
  const groupedEvents = useMemo(() => {
    if (grouping === "none") return { "All Events": filteredEvents };

    const groups: Record<string, EventItem[]> = {};
    filteredEvents.forEach((ev) => {
      let key = "";
      if (grouping === "connection") {
        const connName = connectionNameMap[ev.connection_id] || truncateId(ev.connection_id, 12);
        key = `Connection: ${connName}`;
      } else if (grouping === "event_type") {
        key = `Type: ${ev.event_type}`;
      } else if (grouping === "sender") {
        key = `Sender: ${getSenderName(ev.payload)}`;
      }

      if (!groups[key]) groups[key] = [];
      groups[key].push(ev);
    });
    return groups;
  }, [filteredEvents, grouping, connectionNameMap]);

  const handleReplay = async (id: string) => {
    try {
      await replay.mutateAsync({
        id,
        body: { mode: "requeue", reset_attempts: true },
      });
      showToast.success("Event requeued", id.slice(0, 8));
    } catch (err) {
      showToast.error(
        "Failed to replay",
        err instanceof Error ? err.message : "Unknown error"
      );
    }
  };

  return (
    <div className="space-y-4">
      {/* Advanced Filter Bar */}
      <div className="bg-custom border border-custom rounded-sm p-3 flex flex-wrap items-center gap-3">
        <div className="relative flex-1 min-w-[200px]">
          <Search size={14} className="absolute left-2.5 top-1/2 -translate-y-1/2 text-muted-foreground" />
          <input
            type="text"
            placeholder="Search event ID, type, connection, or payload..."
            value={search}
            onChange={(e) => setSearch(e.target.value)}
            className="w-full pl-8 pr-3 py-1.5 bg-background border border-border rounded-md text-sm focus:outline-none focus:ring-1 focus:ring-primary/40"
          />
        </div>

        <select
          value={status}
          onChange={(e) => setStatus(e.target.value)}
          className="h-8 px-2 bg-background border border-border rounded-md text-sm"
        >
          <option value="all">All Statuses</option>
          <option value="pending">Pending</option>
          <option value="processing">Processing</option>
          <option value="done">Done</option>
          <option value="dead">Dead</option>
        </select>

        <select
          value={connection}
          onChange={(e) => setConnection(e.target.value)}
          className="h-8 px-2 bg-background border border-border rounded-md text-sm max-w-[180px]"
        >
          <option value="all">All Connections</option>
          {uniqueConnections.map((c) => (
            <option key={c} value={c}>
              {connectionNameMap[c] || truncateId(c, 12)}
            </option>
          ))}
        </select>

        <div className="flex items-center gap-2 bg-background border border-border rounded-md px-2 h-8">
          <span className="text-xs text-muted-foreground">From</span>
          <input
            type="date"
            value={dateFrom}
            onChange={(e) => setDateFrom(e.target.value)}
            className="text-sm bg-transparent outline-none"
          />
        </div>

        <div className="flex items-center gap-2 bg-background border border-border rounded-md px-2 h-8">
          <span className="text-xs text-muted-foreground">To</span>
          <input
            type="date"
            value={dateTo}
            onChange={(e) => setDateTo(e.target.value)}
            className="text-sm bg-transparent outline-none"
          />
        </div>

        <div className="flex items-center gap-2 ml-auto">
          <span className="text-xs font-medium text-muted-foreground">Group By:</span>
          <select
            value={grouping}
            onChange={(e) => setGrouping(e.target.value as GroupingType)}
            className="h-8 px-2 bg-background border border-border rounded-md text-sm"
          >
            <option value="none">Flat List</option>
            <option value="connection">Connection</option>
            <option value="event_type">Event Type</option>
            <option value="sender">Sender Name</option>
          </select>
        </div>
      </div>

      <div className="text-xs text-muted-foreground">
        Showing {filteredEvents.length} of {events.length} events
      </div>

      {/* List / Groups */}
      {filteredEvents.length === 0 ? (
        <div className="text-center py-16 bg-muted/30 border border-border rounded-lg">
          <Filter size={40} className="mx-auto text-muted-foreground mb-3 opacity-50" />
          <h3 className="text-lg font-semibold mb-1">No events match</h3>
          <p className="text-sm text-muted-foreground">Try adjusting your filters.</p>
        </div>
      ) : (
        <div className="space-y-4">
          {Object.entries(groupedEvents).map(([groupName, groupItems]) => (
            <EventGroup
              key={groupName}
              name={groupName}
              items={groupItems}
              isGrouped={grouping !== "none"}
              onReplay={handleReplay}
              replayPending={replay.isPending}
              connectionNameMap={connectionNameMap}
            />
          ))}
        </div>
      )}
    </div>
  );
}

/**
 * Safely attempts to extract a human-readable sender name from
 * the event's raw payload. Handles common messaging platforms.
 */
function getSenderName(payload: Record<string, unknown> | null | undefined): string {
  if (!payload) return "Unknown Sender";

  // Use the exact same fallback chain as EventPreview.tsx to ensure
  // grouping is consistent with what the user sees in the list.
  const senderRaw =
    (typeof payload.sender_display_name === "string" && payload.sender_display_name) ||
    (typeof payload.sender_external_id === "string" && payload.sender_external_id) ||
    null;

  return senderRaw || "Unknown Sender";
}

function EventGroup({
  name,
  items,
  isGrouped,
  onReplay,
  replayPending,
  connectionNameMap,
}: {
  name: string;
  items: EventItem[];
  isGrouped: boolean;
  onReplay: (id: string) => void;
  replayPending: boolean;
  connectionNameMap: Record<string, string>;
}) {
  const [isOpen, setIsOpen] = useState(false);

  if (!isGrouped) {
    return (
      <div className="space-y-2">
        {items.map((ev) => (
          <EventRow key={ev.event_id} ev={ev} onReplay={onReplay} replayPending={replayPending} connectionNameMap={connectionNameMap} />
        ))}
      </div>
    );
  }

  return (
    <div className="border border-border rounded-sm bg-card overflow-hidden">
      <button
        onClick={() => setIsOpen(!isOpen)}
        className="w-full flex items-center justify-between p-3 bg-custom hover:bg-muted/40 transition-colors text-sm font-semibold"
      >
        <div className="flex items-center gap-2">
          <span>{name}</span>
          <Badge variant="neutral" className="text-[10px] px-1.5 py-0">
            {items.length}
          </Badge>
        </div>
        {isOpen ? <ChevronUp size={16} /> : <ChevronDown size={16} />}
      </button>

      <AnimatePresence initial={false}>
        {isOpen && (
          <motion.div
            initial={{ height: 0, opacity: 0 }}
            animate={{ height: "auto", opacity: 1 }}
            exit={{ height: 0, opacity: 0 }}
            transition={{ duration: 0.2 }}
            className="overflow-hidden"
          >
            <div className="p-2 space-y-2 border-t border-border">
              {items.map((ev) => (
                <EventRow
                  key={ev.event_id}
                  ev={ev}
                  onReplay={onReplay}
                  replayPending={replayPending}
                  connectionNameMap={connectionNameMap}
                />
              ))}
            </div>
          </motion.div>
        )}
      </AnimatePresence>
    </div>
  );
}

function EventRow({
  ev,
  onReplay,
  replayPending,
  connectionNameMap,
}: {
  ev: EventItem;
  onReplay: (id: string) => void;
  replayPending: boolean;
  connectionNameMap: Record<string, string>;
}) {
  return (
    <div className="border border-card rounded-sm shadow-sm hover:shadow-md p-3 bg-card hover:border-muted transition-colors">
      <div className="flex items-start gap-3">
        <Link
          href={`/automations/events/${ev.event_id}`}
          className="flex-1 min-w-0 hover:opacity-90 transition-opacity"
        >
          <div className="flex items-center gap-2 mb-2 flex-wrap">
            <Badge variant={VARIANT[ev.status] ?? "neutral"}>
              {STATUS_LABEL[ev.status] ?? ev.status}
            </Badge>
            <span className="text-xs font-medium text-foreground">{ev.event_type}</span>
            <span className="text-[10px] text-muted-foreground flex items-center gap-1">
              <Plug size={10} />
              {connectionNameMap[ev.connection_id] || truncateId(ev.connection_id, 8)}
            </span>
            {ev.attempt > 0 && (
              <span className="text-[10px] text-muted-foreground">
                attempt {ev.attempt}/{ev.max_attempts}
              </span>
            )}
            <span className="text-[10px] text-muted-foreground font-mono ml-auto flex items-center gap-2">
              <span title={ev.created_at}>{formatRelativeTime(ev.created_at)}</span>
              <span className="text-border">|</span>
              {truncateId(ev.event_id, 6)}
            </span>
          </div>
          <EventPreview event={ev as never} />
          {ev.error && (
            <p className="text-xs text-destructive mt-2 truncate">
              {JSON.stringify(ev.error).slice(0, 120)}
            </p>
          )}
        </Link>
        <div className="flex items-center gap-1 shrink-0">
          {ev.status === "dead" && (
            <Button
              size="sm"
              variant="outline"
              onClick={() => onReplay(ev.event_id)}
              disabled={replayPending}
              className="gap-1.5"
            >
              <RotateCw size={12} /> Requeue
            </Button>
          )}
          <Link
            href={`/automations/events/${ev.event_id}`}
            className="inline-flex items-center justify-center p-1 rounded text-muted-foreground hover:text-foreground"
            title="View details"
          >
            <ChevronRight size={14} />
          </Link>
        </div>
      </div>
    </div>
  );
}
