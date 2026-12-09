// frontend/src/features/automation/components/MaxCertificateBanner.tsx

"use client";

import { useQuery, useMutation, useQueryClient } from "@tanstack/react-query";
import { ShieldCheck, ShieldAlert, Loader2 } from "lucide-react";
import { Button } from "@/components/ui/button";

// Fetch the current certificate status from the backend.
async function fetchCertStatus() {
  const res = await fetch("/api/automation/v1/max/certificate/status");
  if (!res.ok) throw new Error("Failed to fetch certificate status");
  return res.json();
}

// Trigger the download and installation of the Russian Trusted Root CA.
async function downloadCert() {
  const res = await fetch("/api/automation/v1/max/certificate/download", {
    method: "POST",
  });
  if (!res.ok) {
    const error = await res.json();
    throw new Error(error?.detail?.message || "Download failed");
  }
  return res.json();
}

export function MaxCertificateBanner() {
  const queryClient = useQueryClient();

  const { data: status, isLoading } = useQuery({
    queryKey: ["max-cert-status"],
    queryFn: fetchCertStatus,
    // Re-check every minute in case it was downloaded from another window.
    refetchInterval: 60000,
  });

  const downloadMutation = useMutation({
    mutationFn: downloadCert,
    onSuccess: () => {
      // Invalidate the query to immediately show the green success badge.
      queryClient.invalidateQueries({ queryKey: ["max-cert-status"] });
    },
  });

  if (isLoading) {
    return (
      <div className="flex items-center gap-2 p-3 text-sm text-muted-foreground bg-muted/20 rounded-md border border-border">
        <Loader2 size={16} className="animate-spin" />
        Checking certificate status...
      </div>
    );
  }

  // 1. Certificate is already installed (Green badge)
  if (status?.exists) {
    return (
      <div className="flex items-center gap-2 p-3 text-sm bg-emerald-500/10 border border-emerald-500/30 rounded-md text-emerald-700 dark:text-emerald-300">
        <ShieldCheck size={18} />
        <span>
          Russian Trusted Root CA is installed ({(status.size_bytes / 1024).toFixed(1)} KB)
        </span>
      </div>
    );
  }

  // 2. Certificate is missing (Yellow warning + download button)
  return (
    <div className="p-4 bg-amber-500/10 border border-amber-500/30 rounded-md space-y-3">
      <div className="flex items-start gap-2">
        <ShieldAlert size={20} className="text-amber-600 shrink-0 mt-0.5" />
        <div>
          <h4 className="font-semibold text-amber-800 dark:text-amber-200">
            Certificate Required
          </h4>
          <p className="text-sm text-amber-700/80 dark:text-amber-400/80 mt-1">
            The MAX API uses the Russian Trusted Root CA, which is not installed on this system.
            You must download it before the connection can start.
          </p>
        </div>
      </div>

      {downloadMutation.isError && (
        <p className="text-sm text-red-600 bg-red-50 p-2 rounded">
          {downloadMutation.error.message}
        </p>
      )}

      <Button
        onClick={() => downloadMutation.mutate()}
        disabled={downloadMutation.isPending}
        variant="save"
        size="sm"
        className="w-full sm:w-auto"
      >
        {downloadMutation.isPending ? (
          <>
            <Loader2 size={14} className="mr-2 animate-spin" />
            Downloading...
          </>
        ) : (
          "Download Certificate"
        )}
      </Button>
    </div>
  );
}
