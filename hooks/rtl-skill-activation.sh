#!/bin/sh
# RTL Skill Activation Hook: PreToolUse:Skill and PostToolUse:Skill
#   PreToolUse  — advisory context only: setup and phase prerequisites, and the
#                 rat-init-project template bootstrap.
#   PostToolUse — the Skill call ran: create the completion state that
#                 rtl-skill-completion-gate.sh enforces. PreToolUse runs before the
#                 permission decision and next to other PreToolUse hooks, so state
#                 created there would also start loops for denied or rejected calls.
# Reads completion criteria from skill-completion-criteria.json (plugin root).
# Input without hook_event_name is handled as PreToolUse.

INPUT=$(cat)
SCRIPT_DIR=$(cd "$(dirname "$0")" && pwd)
. "$SCRIPT_DIR/lib/json-util.sh"
. "$SCRIPT_DIR/lib/hook-output-util.sh"
. "$SCRIPT_DIR/lib/rat-dir-util.sh"
. "$SCRIPT_DIR/lib/posix-util.sh"
. "$SCRIPT_DIR/lib/team-gate-util.sh"
. "$SCRIPT_DIR/lib/skill-event-util.sh"
jsonu_detect_parser

CWD=$(jsonu_get_root_string "$INPUT" "cwd")
[ -z "$CWD" ] && CWD="$(pwd)"
PLUGIN_ROOT="${CLAUDE_PLUGIN_ROOT:-$(cd "$(dirname "$0")/.." && pwd)}"
HOOK_EVENT=$(jsonu_get_root_string "$INPUT" "hook_event_name")
[ -z "$HOOK_EVENT" ] && HOOK_EVENT="PreToolUse"

# Extract skill name from tool input
SKILL_NAME=$(skillu_name "$INPUT")

# Only handle rtl-agent-team skills
case "$SKILL_NAME" in
  rtl-agent-team:*)
    SHORT_NAME="${SKILL_NAME#rtl-agent-team:}"
    ;;
  *)
    [ "$HOOK_EVENT" = "PostToolUse" ] && emit_post_continue
    emit_continue ""
    ;;
esac

# Skills that run before project setup or carry reference content only:
# self-reference (rat-init-project, rat-setup), passive policies (*-policy),
# file-extension conventions, and the routing reference.
is_setup_exempt() {
  case "$SHORT_NAME" in
    rat-init-project|rat-setup|*-policy|systemverilog|systemverilog-assertion|systemc|uvm|rtl-orchestrate)
      return 0 ;;
  esac
  return 1
}

# Init advisory: most phase agents initialize a project without setup (Step 0) and cannot
# ask the user, so the main session asks first. No completion loop starts there.
INIT_HINT="[RAT] This project is not initialized. EDA settings and the bundled scripts work without project initialization, but most phase agents run rat-init-project, which adds up to about 40 managed files (runner scripts, rules, guides, a starter example). Before you spawn the first phase agent, ask the user once: initialize, or decline? Do not ask when the user already decided, or when this skill spawns no phase agent; \`INIT=declined\` in your own prompt means that the user declined. If no answer is possible, initialize. To initialize, use /rtl-agent-team:rat-init-project. If the user declines, add the lines \`INIT=declined\` and \`plugin_root=$PLUGIN_ROOT\` to the prompt of every agent you spawn, and tell the user that without .rat/ RTL edits are not tracked and the Stop gate does not check them."
if ! rat_is_project "$CWD"; then
  [ "$HOOK_EVENT" = "PostToolUse" ] && emit_post_continue
  is_setup_exempt && emit_continue ""
  emit_continue "$INIT_HINT"
fi
RAT_DIR=$(rat_project_dir "$CWD")
CWD=$(dirname "$RAT_DIR")  # the project root, even when the session has cd'd into a subdirectory

has_setup_marker() {
  [ -f "$CWD/.claude/rules/rtl-coding-conventions.md" ] || [ -f "$HOME/.claude/rules/rtl-coding-conventions.md" ]
}

if [ "$HOOK_EVENT" != "PostToolUse" ]; then
  # ---- PreToolUse: advisory context only ----
  SETUP_EXTRA_CONTEXT=""
  if [ "$SHORT_NAME" = "rat-init-project" ]; then
    SETUP_EXTRA_CONTEXT="[rat-init-project] Run the explicit template installer from the skill; hooks do not install project files."
  fi

  if ! is_setup_exempt && ! has_setup_marker; then
    emit_continue "$INIT_HINT"
  fi

  # Phase entry soft prerequisites (WARNING only, not blocking — per Asymmetric Phase Gate Design)
  PHASE_PREREQ_WARN=""
  case "$SHORT_NAME" in
    rtl-p4-*|rtl-p4s-*|rat-p4p5-*)
      if [ ! -d "$CWD/docs/phase-3-uarch" ] || [ -z "$(ls "$CWD/docs/phase-3-uarch/" 2>/dev/null)" ]; then
        PHASE_PREREQ_WARN="[PHASE PREREQUISITE] Phase 3 uArch docs not found (docs/phase-3-uarch/). P4 skills expect upstream uArch artifacts."
      fi ;;
    rtl-p5-*|rtl-p5s-*|rtl-p5a-*|rtl-p5b-*)
      if [ ! -d "$CWD/rtl" ] || [ -z "$(ls "$CWD/rtl/" 2>/dev/null)" ]; then
        PHASE_PREREQ_WARN="[PHASE PREREQUISITE] Phase 4 RTL not found (rtl/). P5 skills expect RTL artifacts."
      fi ;;
    rtl-p6-*)
      if [ ! -f "$CWD/reviews/phase-5-verify/final-compliance.md" ]; then
        PHASE_PREREQ_WARN="[PHASE PREREQUISITE] Phase 5 final-compliance.md not found. P6 requires Phase 5 PASS verdict."
      fi ;;
  esac
  if [ -n "$PHASE_PREREQ_WARN" ]; then
    SETUP_EXTRA_CONTEXT="$SETUP_EXTRA_CONTEXT $PHASE_PREREQ_WARN"
  fi
  [ "$HOOK_EVENT" != "UserPromptExpansion" ] && emit_continue "$SETUP_EXTRA_CONTEXT"
fi

# Preserve advisory context collected during UserPromptExpansion even on early exits.
_emit_activation_done() {
  if [ "$HOOK_EVENT" = "UserPromptExpansion" ] && [ -n "${SETUP_EXTRA_CONTEXT:-}" ]; then
    emit_post_context "$SETUP_EXTRA_CONTEXT"
  fi
  emit_post_continue
}

# ---- PostToolUse: the Skill call ran; start its completion loop ----
if ! is_setup_exempt && ! has_setup_marker; then
  [ "$HOOK_EVENT" = "UserPromptExpansion" ] && emit_continue "$INIT_HINT"
  emit_post_continue
fi
STATE_DIR="$RAT_DIR/state"
SKILL_STATE="$STATE_DIR/skill-active.json"
CRITERIA_FILE="$PLUGIN_ROOT/skill-completion-criteria.json"

# Team mode: worker sessions skip skill state management (leader only).
# A stale config is no team mode (teamu_config_is_stale removes it).
TEAM_CONFIG="$STATE_DIR/team-config.json"
if [ -f "$TEAM_CONFIG" ] && ! teamu_config_is_stale "$STATE_DIR"; then
  TEAM_MODE=$(jsonu_get_file_path_bool "$TEAM_CONFIG" "team_mode")
  if [ "$TEAM_MODE" = "true" ]; then
    # In-process teammates and subagents (an agent_id) never drive the leader's loop,
    # whatever the leader value: autopilot's config has no leader at all.
    AGENT_ID=$(jsonu_get_root_string "$INPUT" "agent_id")
    if [ -n "$AGENT_ID" ]; then
      _emit_activation_done
    fi
    SESSION_ID=$(jsonu_session_id "$INPUT")
    LEADER_ID=$(teamu_verified_leader "$STATE_DIR") || LEADER_ID=""
    case "$LEADER_ID" in
      ''|*'<'*|*'$'*) ;;  # unknown/unverified leader: session manages its own loop (fail-closed)
      *)
        # A known other session is not the leader. An unknown session may be the leader,
        # so it starts the loop (fail-closed, as the Stop gates enforce the gate for it).
        if [ -n "$SESSION_ID" ] && [ "$SESSION_ID" != "$LEADER_ID" ]; then
          _emit_activation_done
        fi
        ;;
    esac
  fi
fi

# G6: Re-invocation handling — reset counter for same skill, skip for different skill
if [ -f "$SKILL_STATE" ]; then
  CURRENT_SKILL=$(sed -n 's/.*"skill"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p' "$SKILL_STATE")
  if [ "$CURRENT_SKILL" = "$SHORT_NAME" ]; then
    # Same skill re-invoked: user intentionally restarting — reset counter
    rm -f "$SKILL_STATE"
  else
    _emit_activation_done
  fi
fi

# Read criteria for this skill from config
if [ ! -f "$CRITERIA_FILE" ]; then
  _emit_activation_done
fi

# Extract criteria for this skill using grep+sed (no jq dependency)
CRITERIA=$(sed -n "s/.*\"${SHORT_NAME}\"[[:space:]]*:[[:space:]]*\"\([^\"]*\)\".*/\1/p" "$CRITERIA_FILE")

if [ -z "$CRITERIA" ]; then
  # No criteria defined for this skill, allow without loop
  _emit_activation_done
fi

# Create state file atomically (safe under concurrent writes)
mkdir -p "$STATE_DIR"
TIMESTAMP=$(date -u +%Y-%m-%dT%H:%M:%SZ 2>/dev/null || date +%Y-%m-%dT%H:%M:%S+00:00)
ratu_state_write "$SKILL_STATE" << SKILLEOF
{
  "skill": "${SHORT_NAME}",
  "active": true,
  "iteration": 1,
  "max_iterations": 5,
  "use_escalation_ladder": true,
  "strategy": "primary",
  "dynamic_prompt": "",
  "pending": "${CRITERIA}",
  "all_complete": false,
  "compliance_authority": null,
  "max_primary": null,
  "max_fallback": null,
  "started_at": "${TIMESTAMP}"
}
SKILLEOF

# Audit: log skill_invoke event
_AUDIT_LIB="$SCRIPT_DIR/lib/audit-util.sh"
if [ -f "$_AUDIT_LIB" ]; then
  . "$SCRIPT_DIR/lib/flock-util.sh"
  . "$_AUDIT_LIB"
  _SKI_SID=$(audit_session_id "$CWD")
  if [ -n "$_SKI_SID" ] && [ -d "$RAT_DIR/audit/$_SKI_SID" ]; then
    _SKI_SAFE=$(jsonu_escape "$SHORT_NAME")
    _SKI_PHASE=""
    # Resolve phase from spawn-context-util if available
    _SKI_SCTX="$SCRIPT_DIR/lib/spawn-context-util.sh"
    if [ -f "$_SKI_SCTX" ]; then
      . "$_SKI_SCTX"
      _SKI_PHASE=$(sctx_skill_to_phase "$SHORT_NAME")
    fi
    [ -z "$_SKI_PHASE" ] && _SKI_PHASE="null"
    audit_trace_append "$CWD" \
      "{\"event\":\"skill_invoke\",\"agent\":\"${_SKI_SAFE}\",\"phase\":${_SKI_PHASE},\"detail\":\"Skill ${_SKI_SAFE} invoked with criteria: ${CRITERIA}\",\"status\":\"started\"}" \
      >/dev/null
  fi
fi

emit_post_context "${SETUP_EXTRA_CONTEXT:-} [RTL Skill Completion Loop ACTIVATED] Skill ${SHORT_NAME} has started. Completion criteria: ${CRITERIA}. Stopping before every criterion is met returns the remaining criteria to you. When complete, set all_complete to true in ${SKILL_STATE}"
