/** Describe the saved recording, independently of the current model selector. */
type ModelSnapshot = { model_code?: string; speech_input?: { model_code?: string } };
type VoiceJobIdentity = ModelSnapshot & { execution?: "cloud" | "local"; remote?: ModelSnapshot };

const modelLabels: Record<string, string> = {
  "rh-indextts2": "IndexTTS2",
  "rh-indextts25": "IndexTTS 2.5",
  "aihotbear-tts": "普通版",
  "rh-minimax-speech": "MiniMax",
  "rh-dialect-speech": "四川话配音",
  "rh-multidialect-speech": "方言配音（自动）",
};

export function voiceJobModelLabel(job: VoiceJobIdentity, remote?: ModelSnapshot): string {
  const code = job.speech_input?.model_code || job.model_code
    || job.remote?.speech_input?.model_code || job.remote?.model_code
    || remote?.speech_input?.model_code || remote?.model_code;
  if (code && Object.hasOwn(modelLabels, code)) return modelLabels[code];
  if (job.execution === "local") return "本机配音";
  if (code === "provider-default") return "默认云端配音";
  return code ? "云端配音" : "云端配音（模型未记录）";
}
