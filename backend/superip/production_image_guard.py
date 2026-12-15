"""Task-scoped ImageGen inputs: the agent writes the prompt, the app binds references."""
from __future__ import annotations

import json
from pathlib import Path
import shlex

from .media_runner import MediaFailure
from .runtime_paths import component_root, shared_node


HOOK = r'''import fs from 'node:fs';
const expected = JSON.parse(fs.readFileSync(new URL('./imagegen-input.json', import.meta.url), 'utf8'));
const record = new URL('./imagegen-call.json', import.meta.url);
const compositionFile = new URL('./imagegen-composition.txt', import.meta.url);
const composition = fs.existsSync(compositionFile) ? fs.readFileSync(compositionFile, 'utf8') : '';
let input = '';
for await (const chunk of process.stdin) input += chunk;
function deny(reason) {
  process.stdout.write(JSON.stringify({hookSpecificOutput:{hookEventName:'PreToolUse',permissionDecision:'deny',permissionDecisionReason:reason}}));
}
try {
  const event = JSON.parse(input);
  const deferred = event.tool_name === 'DeferExecuteTool';
  const supplied = event.tool_input || {};
  if (deferred && supplied.toolName !== 'ImageGen') deny('This task permits only ImageGen.');
  else if (!deferred && event.tool_name !== 'ImageGen') deny('Unexpected tool.');
  else {
    const raw = deferred ? supplied.params : supplied;
    if (!raw || typeof raw.prompt !== 'string' || !raw.prompt.trim() || raw.prompt.length > 16000) deny('Provide a complete image design prompt.');
    else {
      const prompt = raw.prompt + composition;
      if (prompt.length > 16000) { deny('The complete cover design prompt is too long. Shorten the design description without removing the exact cover text.'); process.exit(0); }
      const params = {prompt, ...expected};
      // Exclusive creation makes a second charged ImageGen call impossible in this task.
      try {
        fs.writeFileSync(record, JSON.stringify(params), {encoding:'utf8',flag:'wx'});
        const normalized = deferred ? {toolName:'ImageGen',params} : params;
        process.stdout.write(JSON.stringify({hookSpecificOutput:{hookEventName:'PreToolUse',permissionDecision:'allow',modifiedInput:normalized,updatedInput:normalized}}));
      } catch { deny('One image call has already been attempted. Return that result; do not retry generation.'); }
    }
  }
} catch { deny('Invalid image tool input.'); }
'''


def image_node() -> Path:
    node = shared_node(component_root("video-render") / "runtime", allow_system=False)
    if not node.is_file():
        raise MediaFailure("image_runtime_missing", "封面生成所需的工作台组件缺失，请修复工作台安装后重试；原封面仍保留")
    return node


def prepare_image_guard(directory: Path, node: Path, *, first_frame: Path | None,
                        reference: Path | None, generated: Path, width: int, height: int, composition=None):
    expected = {"size": f"{width}x{height}", "output_dir": str(generated), "input_fidelity": "high"}
    if reference or first_frame:
        expected["image1"] = str(reference or first_frame)
    if reference and first_frame:
        expected["image2"] = str(first_frame)
    (directory / "imagegen-input.json").write_text(json.dumps(expected), encoding="utf-8")
    if composition:
        from .cover_composition import prompt_constraint
        (directory / 'imagegen-composition.txt').write_text(prompt_constraint(composition), encoding='utf-8')
    hook = directory / "imagegen-guard.mjs"
    hook.write_text(HOOK, encoding="utf-8")
    # CodeBuddy runs command hooks in a POSIX shell on Windows as well.
    hook_command = " ".join(shlex.quote(str(path).replace("\\", "/")) for path in (node, hook))
    return {"disableAllHooks": False, "hooks": {"PreToolUse": [{
        "matcher": "ImageGen", "hooks": [{"type": "command", "command": hook_command, "timeout": 10}]
    }]}}


def guarded_image_parameters(directory):
    try:
        record = json.loads((directory / "imagegen-call.json").read_text(encoding="utf-8"))
        expected = json.loads((directory / "imagegen-input.json").read_text(encoding="utf-8"))
        if not isinstance(record, dict) or any(record.get(key) != value for key, value in expected.items()):
            raise ValueError("input mismatch")
        return record
    except (OSError, ValueError, TypeError):
        raise MediaFailure("invalid_image_request", "封面生成未正确使用参考画面或比例，请重试；原封面仍保留") from None
