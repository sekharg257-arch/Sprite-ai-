import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { ControlDrawer } from "../components/ControlDrawer";
import { ApprovalModal } from "../hitl/ApprovalModal";
import { KillSwitchBar } from "../hitl/KillSwitchBar";
import { OrbCanvas } from "../orb/OrbCanvas";
import { RepoEnginesPanel } from "../panels/RepoEnginesPanel";
import { RepoUpdatePanel } from "../panels/RepoUpdatePanel";
import { SelfDevPanel } from "../panels/SelfDevPanel";
import { AuditTimeline } from "../timeline/AuditTimeline";
import { MemoryInspector } from "../timeline/MemoryInspector";
import { SkillDrawer } from "../timeline/SkillDrawer";

describe("Sprite HUD components", () => {
  it("renders all 5 orb states with fallback when WebGL is absent", () => {
    const states = ["IDLE", "LISTENING", "THINKING", "SPEAKING", "EXECUTING"] as const;
    for (const s of states) {
      const { unmount } = render(<OrbCanvas state={s} activity="COGNITION" />);
      expect(screen.getByTestId("orb-container")).toHaveAttribute("data-orb-state", s);
      expect(screen.getByText(s)).toBeInTheDocument();
      unmount();
    }
  });

  it("renders HITL approval modal and invokes approve/reject callbacks", () => {
    const onApprove = vi.fn();
    const onReject = vi.fn();
    render(
      <ApprovalModal
        proposal={{
          proposal_id: "p-1",
          tool_name: "write_file",
          server_id: "fs",
          args: { path: "notes.txt" },
          risk_tier: 2,
          summary: "Write note",
          source_trust: "untrusted_web",
        }}
        onApprove={onApprove}
        onReject={onReject}
      />,
    );
    expect(screen.getByText(/untrusted_web/i)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Approve" }));
    expect(onApprove).toHaveBeenCalledWith("p-1");
    fireEvent.click(screen.getByRole("button", { name: "Reject" }));
    expect(onReject).toHaveBeenCalledWith("p-1");
  });

  it("toggles emergency stop and resume callbacks", () => {
    const onKill = vi.fn();
    const onReset = vi.fn();
    const { rerender } = render(<KillSwitchBar killed={false} onKill={onKill} onReset={onReset} />);
    fireEvent.click(screen.getByRole("button", { name: /Emergency Stop/i }));
    expect(onKill).toHaveBeenCalledTimes(1);

    rerender(<KillSwitchBar killed={true} onKill={onKill} onReset={onReset} />);
    fireEvent.click(screen.getByRole("button", { name: /Resume Core/i }));
    expect(onReset).toHaveBeenCalledTimes(1);
  });

  it("renders audit timeline, skill drawer, and memory inspector", () => {
    render(
      <>
        <AuditTimeline
          entries={[
            {
              event_id: "e1",
              event_type: "tool_completed",
              orb_state: "IDLE",
              activity: "CODE",
              summary: "Ran unit tests",
              ts: "2026-12-26T00:00:00Z",
            },
          ]}
        />
        <SkillDrawer
          skills={[
            { skill_id: "s1", name: "tdd-guide", domain: "engineering", trigger: "write tests first" },
          ]}
        />
        <MemoryInspector
          facts={[
            { id: "f1", category: "hardware", key: "gpu", value: "RTX 3050 6GB", source_trust: "user" },
          ]}
        />
      </>,
    );
    expect(screen.getByText("tool_completed")).toBeInTheDocument();
    expect(screen.getByText("tdd-guide")).toBeInTheDocument();
    expect(screen.getByText("RTX 3050 6GB")).toBeInTheDocument();
  });

  it("renders adjustable RepoUpdatePanel controls and invokes callbacks", () => {
    const onChangeMode = vi.fn();
    const onChangeMaxSkills = vi.fn();
    const onChangeNumCtx = vi.fn();
    const onTogglePin = vi.fn();
    render(
      <RepoUpdatePanel
        repos={[
          {
            owner: "open-jarvis",
            repo: "OpenJarvis",
            url: "https://github.com/open-jarvis/OpenJarvis.git",
            sha: "abc1234",
            action: "synced_existing",
            license: "MIT",
            copyleft_warning: false,
            stack: ["Python"],
            updated_at: "2026-12-26T00:00:00Z",
          },
        ]}
        busy={false}
        statusMsg=""
        repoMode="all"
        maxActiveSkills={8}
        numCtx={2048}
        pinnedRepos={[]}
        onIngest={vi.fn()}
        onUpdateAll={vi.fn()}
        onChangeMode={onChangeMode}
        onChangeMaxSkills={onChangeMaxSkills}
        onChangeNumCtx={onChangeNumCtx}
        onTogglePin={onTogglePin}
      />,
    );
    expect(screen.getByText(/Using 1\/1 repos/i)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Smart FTS" }));
    expect(onChangeMode).toHaveBeenCalledWith("smart");
    fireEvent.change(screen.getByLabelText("Max Deep Skills"), { target: { value: "16" } });
    expect(onChangeMaxSkills).toHaveBeenCalledWith(16);
    fireEvent.change(screen.getByLabelText("Ollama Context Window"), { target: { value: "4096" } });
    expect(onChangeNumCtx).toHaveBeenCalledWith(4096);
    fireEvent.click(screen.getByRole("button", { name: "Pin" }));
    expect(onTogglePin).toHaveBeenCalledWith("OpenJarvis", true);
  });

  it("renders RepoEnginesPanel with ON/OFF switches, probe, and search callbacks", () => {
    const onToggle = vi.fn();
    const onProbe = vi.fn();
    const onSearchFiles = vi.fn();
    render(
      <RepoEnginesPanel
        engines={[
          {
            id: "faster-whisper",
            name: "faster-whisper",
            category: "voice",
            capability: "Offline CPU int8 STT",
            status: "live_ready",
            enabled: true,
            present: true,
            module_installed: true,
            binary_installed: false,
            install_hint: "",
            license_note: "",
            watcher_running: false,
          },
          {
            id: "openviking",
            name: "OpenViking",
            category: "memory",
            capability: "AGPLv3 isolated reference",
            status: "license_isolated",
            enabled: false,
            present: true,
            module_installed: false,
            binary_installed: false,
            install_hint: "Kept disabled",
            license_note: "AGPLv3",
            watcher_running: false,
          },
        ]}
        summary={{ total: 2, enabled: 1, live_ready: 1, searchable: 0, needs_setup: 0, isolated: 1 }}
        statusMsg=""
        onToggle={onToggle}
        onProbe={onProbe}
        onSearchFiles={onSearchFiles}
      />,
    );
    expect(screen.getByText(/LIVE READY/i)).toBeInTheDocument();
    expect(screen.getByLabelText("Toggle OpenViking")).toBeDisabled();
    fireEvent.click(screen.getByLabelText("Toggle faster-whisper"));
    expect(onToggle).toHaveBeenCalledWith("faster-whisper", false);
    fireEvent.click(screen.getAllByRole("button", { name: "Test" })[0]);
    expect(onProbe).toHaveBeenCalledWith("faster-whisper");
    fireEvent.change(screen.getByPlaceholderText("Search real repo code/docs..."), { target: { value: "vad" } });
    fireEvent.click(screen.getByRole("button", { name: "Find" }));
    expect(onSearchFiles).toHaveBeenCalledWith("faster-whisper", "vad");
  });

  it("renders SelfDevPanel diff preview and triggers draft/apply/rollback callbacks", () => {
    const onDraft = vi.fn();
    const onApply = vi.fn();
    const onRollback = vi.fn();
    render(
      <SelfDevPanel
        files={["01_core/sprite_core/brain.py"]}
        pendingDraft={{
          draft_id: "sd-123",
          path: "01_core/sprite_core/brain.py",
          summary: "Update greeting",
          diff: "-old\n+new",
          created_at: "2026-12-26T00:00:00Z",
        }}
        history={[
          {
            draft_id: "sd-100",
            path: "01_core/sprite_core/brain.py",
            summary: "Prior edit",
            status: "applied_verified",
            applied_at: "2026-12-26T00:00:00Z",
            rolled_back: false,
          },
        ]}
        busy={false}
        statusMsg=""
        onDraft={onDraft}
        onApply={onApply}
        onDiscard={vi.fn()}
        onRollback={onRollback}
      />,
    );
    fireEvent.change(screen.getByPlaceholderText(/Describe edit goal/i), { target: { value: "add helper" } });
    fireEvent.click(screen.getByRole("button", { name: "Draft" }));
    expect(onDraft).toHaveBeenCalledWith("01_core/sprite_core/brain.py", "add helper");
    fireEvent.click(screen.getByRole("button", { name: "Approve & Verify" }));
    expect(onApply).toHaveBeenCalledWith("sd-123");
    fireEvent.click(screen.getByRole("button", { name: "Undo" }));
    expect(onRollback).toHaveBeenCalledWith("sd-100");
  });

  it("renders ControlDrawer Self-Heal tab, toggles auto_apply_code_patches, and triggers diagnose", () => {
    const onSelectTab = vi.fn();
    const onUpdateSelfHealConfig = vi.fn();
    const onRunSelfHealDiagnose = vi.fn();
    render(
      <ControlDrawer
        open={true}
        activeTab="selfheal"
        onSelectTab={onSelectTab}
        onClose={vi.fn()}
        engines={[]}
        engineSummary={null}
        engineMsg=""
        onToggleEngine={vi.fn()}
        onProbeEngine={vi.fn()}
        onSearchEngineFiles={vi.fn()}
        selfDevFiles={[]}
        selfDevDraft={null}
        selfDevHistory={[]}
        selfDevBusy={false}
        selfDevMsg=""
        onSelfDevDraft={vi.fn()}
        onSelfDevApply={vi.fn()}
        onSelfDevDiscard={vi.fn()}
        onSelfDevRollback={vi.fn()}
        skills={[]}
        facts={[]}
        repos={[]}
        repoBusy={false}
        repoMsg=""
        repoMode="all"
        maxActiveSkills={8}
        numCtx={2048}
        pinnedRepos={[]}
        onIngestRepo={vi.fn()}
        onUpdateAllRepos={vi.fn()}
        onChangeRepoMode={vi.fn()}
        onChangeMaxSkills={vi.fn()}
        onChangeNumCtx={vi.fn()}
        onTogglePin={vi.fn()}
        selfHealStatus={{
          ok: true,
          auto_runtime_heal: true,
          auto_apply_code_patches: false,
          vision_diagnostics: true,
          vision_ready: true,
          max_attempts_per_hour: 2,
          cooldown_s: 45,
          active_circuit_breakers: 1,
          incidents_logged: 4,
          recent: [{ kind: "ollama_restart", status: "ok", reason: "Recovered GPU-0" }],
        }}
        selfHealBusy={false}
        selfHealMsg=""
        onUpdateSelfHealConfig={onUpdateSelfHealConfig}
        onRunSelfHealDiagnose={onRunSelfHealDiagnose}
        apiKeys={[]}
        theme="spiderman"
        onThemeChange={vi.fn()}
        onSaveKey={vi.fn()}
        onDeleteKey={vi.fn()}
        audit={[]}
      />,
    );

    expect(screen.getByRole("tab", { name: "Self-Heal" })).toHaveAttribute("aria-selected", "true");
    expect(screen.getByText(/auto_runtime_heal/i)).toBeInTheDocument();
    expect(screen.getByText(/auto_apply_code_patches/i)).toBeInTheDocument();
    expect(screen.getByText(/vision_diagnostics/i)).toBeInTheDocument();
    expect(screen.getByTestId("self-heal-breakers")).toHaveTextContent("1");
    expect(screen.getByTestId("self-heal-incidents")).toHaveTextContent("4");
    expect(screen.getByText("Recovered GPU-0")).toBeInTheDocument();

    fireEvent.click(screen.getByRole("switch", { name: "Toggle Auto-Apply Code Patches" }));
    expect(onUpdateSelfHealConfig).toHaveBeenCalledWith({ auto_apply_code_patches: true });

    fireEvent.click(screen.getByRole("button", { name: "Run Diagnose" }));
    expect(onRunSelfHealDiagnose).toHaveBeenCalledTimes(1);
  });
});
