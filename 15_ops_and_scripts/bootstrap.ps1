param(
  [switch]$SkipClone,
  [switch]$OnlyLock
)
$ErrorActionPreference = "Stop"

$Root = "C:\SpriteAssistant"
$Dirs = @(
  "00_docs_and_specs",
  "01_core\sprite_core",
  "02_models\sprite_models", "02_models\profiles",
  "03_voice_and_audio\sprite_voice", "03_voice_and_audio\sidecars\personaplex_wsl",
  "04_vision_and_gesture\sprite_vision",
  "05_memory_and_context\sprite_memory", "05_memory_and_context\sidecars\agentmemory_mcp", "05_memory_and_context\sidecars\openviking_agpl",
  "06_computer_use\sprite_desktop", "06_computer_use\deskdive_mcp",
  "07_browser_engine\sprite_browser", "07_browser_engine\obscura_bin", "07_browser_engine\chromium_fallback",
  "08_sandbox_and_exec\sprite_exec", "08_sandbox_and_exec\noca_openshell_wsl", "08_sandbox_and_exec\skill_forge",
  "09_channels_and_gateways\sprite_gateways",
  "10_ui_hud\src\orb", "10_ui_hud\src\hitl", "10_ui_hud\src\timeline", "10_ui_hud\src\design_tokens",
  "11_skills_registry\sprite_skills", "11_skills_registry\engineering", "11_skills_registry\science",
  "11_skills_registry\security", "11_skills_registry\design_ui", "11_skills_registry\diagrams", "11_skills_registry\custom_signed",
  "12_legacy_projects",
  "13_vendor_reference",
  "14_evals_and_tests\unit", "14_evals_and_tests\integration", "14_evals_and_tests\e2e",
  "14_evals_and_tests\security_redteam", "14_evals_and_tests\benchmarks",
  "15_ops_and_scripts"
)
foreach ($d in $Dirs) {
  New-Item -ItemType Directory -Force -Path (Join-Path $Root $d) | Out-Null
}

# Ordered list matching REPO_LOCK.yaml (excludes react.gitspider, skydive, opencv full repo)
$RefSpecs = @(
  @{ name="OpenJarvis"; url="https://github.com/open-jarvis/OpenJarvis.git"; license="Apache-2.0"; role="core_spine" },
  @{ name="OpenUltron"; url="https://github.com/codeWithNitish01/OpenUltron.git"; license="Apache-2.0"; role="hitl_pilot_voiceid_android" },
  @{ name="Ultron"; url="https://github.com/AbuZar-Ansarii/Ultron.git"; license="MIT"; role="orb_states_and_dsp_filter_no_hotload" },
  @{ name="Friday"; url="https://github.com/alimaandev/Friday.git"; license="MIT"; role="ui_zen_orb_rag_kg" },
  @{ name="open-interpreter-rs"; url="https://github.com/OpenInterpreter/open-interpreter.git"; license="Apache-2.0"; role="sandbox_exec_wsl2_docker" },
  @{ name="mem0"; url="https://github.com/mem0ai/mem0.git"; license="Apache-2.0"; role="three_tier_memory" },
  @{ name="agentmemory"; url="https://github.com/rohitg00/agentmemory.git"; license="Apache-2.0 (iii runtime: Elastic-2.0)"; role="optional_mcp_sidecar" },
  @{ name="OpenViking"; url="https://github.com/volcengine/OpenViking.git"; license="AGPLv3 core (SDKs Apache-2.0)"; role="disabled_by_default_isolated_sidecar" },
  @{ name="browser-use"; url="https://github.com/browser-use/browser-use.git"; license="MIT"; role="browser_agent" },
  @{ name="obscura"; url="https://github.com/h4ckf0r0day/obscura.git"; license="Apache-2.0"; role="cdp_browser_backend" },
  @{ name="DeskDive"; url="https://github.com/lymvista/DeskDive.git"; license="MIT OR Apache-2.0"; role="primary_desktop_mcp" },
  @{ name="freefall"; url="https://github.com/walidboulanouar/freefall.git"; license="MIT"; role="voice_click_loop_pattern" },
  @{ name="NOCA"; url="https://github.com/NVIDIA/NOCA.git"; license="Apache-2.0"; role="optional_openshell_vm_sandbox" },
  @{ name="personaplex"; url="https://github.com/NVIDIA/personaplex.git"; license="MIT code / NVIDIA Open Model / CC-BY-4.0 Moshi"; role="optional_wsl2_voice_sidecar" },
  @{ name="hermes-agent"; url="https://github.com/NousResearch/hermes-agent.git"; license="MIT"; role="gateway_and_plugin_contract" },
  @{ name="scientific-agent-skills"; url="https://github.com/K-Dense-AI/scientific-agent-skills.git"; license="MIT"; role="lazy_skill_pack" },
  @{ name="Anthropic-Cybersecurity-Skills"; url="https://github.com/mukul975/Anthropic-Cybersecurity-Skills.git"; license="Apache-2.0"; role="lazy_skill_pack" },
  @{ name="diagram-design"; url="https://github.com/cathrynlavery/diagram-design.git"; license="MIT"; role="lazy_skill_pack" },
  @{ name="ui-ux-pro-max-skill"; url="https://github.com/nextlevelbuilder/ui-ux-pro-max-skill.git"; license="MIT"; role="lazy_skill_pack_and_tokens" },
  @{ name="superpowers"; url="https://github.com/obra/superpowers.git"; license="MIT"; role="lazy_skill_pack_dev" },
  @{ name="awesome-harness-engineering"; url="https://github.com/ai-boost/awesome-harness-engineering.git"; license="VERIFY_ON_CLONE"; role="reference_only" },
  @{ name="awesome-llm-apps"; url="https://github.com/Shubhamsaboo/awesome-llm-apps.git"; license="Apache-2.0"; role="reference_only" }
)

$RefDir = Join-Path $Root "13_vendor_reference"
$LockLines = @(
  "version: 1",
  "excluded:",
  '  - input: "https://github.com/react/react.gitspider"',
  '    reason: "Malformed URL; React 19 installed via npm inside 10_ui_hud."',
  '  - input: "https://github.com/skydive-project/skydive.git"',
  '    reason: "Archived Go/Gremlin network analyzer; unrelated to OpenAI Skydive."',
  '  - input: "https://github.com/opencv/opencv.git"',
  '    reason: "Consumed via opencv-python-headless wheel (Apache-2.0 >= 4.5.0)."',
  "repos:"
)

foreach ($spec in $RefSpecs) {
  $Target = Join-Path $RefDir $spec.name
  $Sha = "UNCLONED"
  if (-not $SkipClone -and -not $OnlyLock -and -not (Test-Path (Join-Path $Target ".git"))) {
    Write-Host "[clone] $($spec.name) ..."
    $env:GIT_TERMINAL_PROMPT = "0"
    git clone --depth 1 --quiet $spec.url $Target 2>$null
  }
  if (Test-Path (Join-Path $Target ".git")) {
    $Sha = (git -C $Target rev-parse HEAD 2>$null).Trim()
    if (-not $Sha) { $Sha = "UNKNOWN" }
  }
  $LockLines += "  - name: $($spec.name)"
  $LockLines += "    url: $($spec.url)"
  $LockLines += "    license: `"$($spec.license)`""
  $LockLines += "    role: $($spec.role)"
  $LockLines += "    commit_sha: `"$Sha`""
}

$LockPath = Join-Path $Root "00_docs_and_specs\REPO_LOCK.yaml"
[System.IO.File]::WriteAllLines($LockPath, $LockLines, (New-Object System.Text.UTF8Encoding($false)))
Write-Host "[ok] Wrote $LockPath"
# For DeskDive and obscura Windows release binaries, download checksum-verified zips from GitHub Releases
# into 06_computer_use\deskdive_mcp\bin and 07_browser_engine\obscura_bin\bin (never pipe irm | iex).
