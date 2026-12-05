<#
  codex_run.ps1 - daily agent-driven trigger for the LinkedIn page poster.
  Invoked by the Windows Scheduled Task "AgentPalisade-LinkedIn-Daily". Runs
  Claude Code headless (`claude -p`); the agent follows AGENTS.md (runs
  post_next.ps1, verifies the log, reports one line). The deterministic script
  does the real posting. The file keeps its old name so the scheduled task does
  not need to change; it ran `codex exec` until 2026-12-04, when the Codex login
  expired and the company-page post failed.

  Manual test:  powershell -ExecutionPolicy Bypass -File codex_run.ps1
#>
$ErrorActionPreference = "Continue"
$Dir  = Split-Path -Parent $MyInvocation.MyCommand.Path
$Log  = Join-Path $Dir "codex_run_log.txt"     # our own markers, never shared
$Out  = Join-Path $Dir "agent_stdout.txt"      # agent final messages, appended per run
$Err  = Join-Path $Dir "agent_stderr.txt"      # agent chatter + warnings
$Last = Join-Path $Dir "agent_last_message.txt"

$prompt = "Publish the next queued LinkedIn article to the Agent Palisade company page. Follow AGENTS.md in this directory exactly."

# Our log is kept separate from the agent's redirected output files, and writes
# retry, so a stray lock on one of them can never take down the run itself.
function Write-Log($msg) {
  foreach ($i in 1..5) {
    try { Add-Content -Path $Log -Value $msg -Encoding utf8 -ErrorAction Stop; return }
    catch { Start-Sleep -Milliseconds 200 }
  }
  Write-Host $msg
}

# Top up the company-page queue before anything posts. That queue pairs a hand-written
# blurb with the article's dev.to URL, and the URL only exists after the daily publisher
# puts the piece live, so this runs every day and appends whatever became postable. The
# lane sat dry from 07-21 to 07-26 without it, because "queue empty" and "healthy" look
# identical in the log.
$Py = "C:\Coding Space\job-app\job_app_agent\.venv\Scripts\python.exe"
if (Test-Path $Py) {
  $topup = & $Py (Join-Path $Dir "company_top_up.py") 2>&1
  foreach ($line in $topup) { Write-Log ("topup: {0}" -f $line) }
}

Write-Log ("`n==== {0} : claude -p start ====" -f (Get-Date -Format "yyyy-MM-dd HH:mm:ss"))

# Count what is actually posted before and after. The agent exits 0 whenever it
# successfully REPORTS an outcome, including "skipped: bridge down", so its exit
# code says nothing about whether an article went out. On 07-16 and 07-17 the
# bridge was down and the task still recorded a clean success. Check the state
# file instead of trusting the agent's self-report.
# Both counters wrap the parenthesised result, NOT the raw pipeline. PowerShell
# 5.1's ConvertFrom-Json emits a JSON array as ONE object, so
# `@(Get-Content x | ConvertFrom-Json).Count` is 1 no matter how long the array
# is. That made the queue look empty and turned the no-op guard below into the
# success report it was written to prevent.
function Get-PostedCount {
  try { @((Get-Content (Join-Path $Dir "posted.json") -Raw | ConvertFrom-Json).posted).Count }
  catch { -1 }
}
function Get-QueuedCount {
  try { @((Get-Content (Join-Path $Dir "queue.json") -Raw | ConvertFrom-Json)).Count }
  catch { 0 }
}
$before = Get-PostedCount

# Run through cmd so PowerShell never touches the child's streams: npm shims
# turn node's stderr into red NativeCommandError records, and <NUL closes stdin
# so the CLI never waits on a tty. $LASTEXITCODE still comes back intact.
#
# Least privilege: --permission-mode dontAsk denies every tool not listed in
# --allowedTools, so the agent can run the poster and read files, nothing else
# (no edits, no other commands). --setting-sources project,local keeps the
# user-level allow rules out (with them, `npm -v` and friends were allowed),
# --strict-mcp-config loads no MCP servers (Gmail send etc.), and --tools caps
# the built-ins. Tested 2026-12-04: npm and file creation denied, read-only
# git status allowed. Sonnet is plenty for run-and-report.
# Drop any API key from this process so the run bills the Claude subscription,
# never paid API credits.
Remove-Item Env:ANTHROPIC_API_KEY -ErrorAction SilentlyContinue
$poster = "powershell -ExecutionPolicy Bypass -File post_next.ps1 -Max 1"
$cmdLine = 'cd /d "{0}" && claude.cmd -p "{1}" --model sonnet --setting-sources project,local --strict-mcp-config --tools Bash,PowerShell,Read --permission-mode dontAsk --allowedTools "Bash({2})" "PowerShell({2})" "Read" --no-session-persistence 1>"{3}" 2>>"{4}" <NUL' `
  -f $Dir, $prompt, $poster, $Last, $Err
& cmd /c $cmdLine
$code = $LASTEXITCODE
if (Test-Path $Last) {
  Add-Content -Path $Out -Value ("[{0}] {1}" -f (Get-Date -Format "yyyy-MM-dd HH:mm:ss"), ((Get-Content $Last -Raw) -replace '\s+$', '')) -Encoding utf8
}
Write-Log ("==== {0} : claude -p end (exit {1}) ====" -f (Get-Date -Format "yyyy-MM-dd HH:mm:ss"), $code)

$after = Get-PostedCount
$fail = $false
if ($code -eq 0 -and $after -le $before) {
  $queued = Get-QueuedCount
  if ($queued -gt 0 -and $after -ge $queued) {
    Write-Log "queue empty - nothing left to post"
  } else {
    Write-Log "NOTHING POSTED (still $after of $queued) - failing so the run is not recorded as a success"
    $fail = $true
  }
}

# Personal-profile lane, same queue and same daily cadence, run SEQUENTIALLY here rather
# than as its own scheduled task so the two lanes never drive a browser at the same time.
# It keeps its own state file (posted_personal.json) and its own duplicate guard, so a
# failure on either side leaves the other untouched.
#
# Since 2026-07-26 this lane runs article_cdp.py on the debug Chrome (:9222) instead of
# post_personal.ps1 on the Kimi bridge. Kimi can only fire synthetic events, and the
# article editor's Style dropdown ignores those, so every article it published came out
# as one flat wall of paragraphs with no headings and no cover image. Playwright-over-CDP
# clicks are real, so headings, bullet lists, code blocks and the cover upload all work.
# Python comes from the job-app venv, the only env here with Playwright installed ($Py
# is set at the top of this script, where the queue top-up uses it too).
Write-Log ("---- {0} : personal lane start ----" -f (Get-Date -Format "HH:mm:ss"))
if (Test-Path $Py) {
  # --from-published: queue.json only ever held the first 12 pieces. Everything the
  # content engine has published to dev.to since then is in _manual/published/, so the
  # drip keeps going instead of stopping at 12.
  & $Py (Join-Path $Dir "article_cdp.py") --next --max 1 --from-published
  Write-Log ("---- {0} : personal lane end (exit {1}) ----" -f (Get-Date -Format "HH:mm:ss"), $LASTEXITCODE)
} else {
  Write-Log ("---- {0} : personal lane SKIPPED (no python at {1}) ----" -f (Get-Date -Format "HH:mm:ss"), $Py)
}

if ($fail) { exit 4 }
exit $code
