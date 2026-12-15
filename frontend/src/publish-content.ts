import { composeTopics } from "./channel-copy";

export type PublishOptionValue = string | number | boolean;

export type PublishContentEdit = {
  override: boolean;
  contentSource?: "shared" | "channel";
  title: string;
  body: string;
  option: Record<string, PublishOptionValue>;
};

export type PublishContentMetadata = {
  title?: string;
  body?: string;
  tags?: string[];
  coverDataUrl?: string;
  channelCovers?: Record<string, string>;
  channelMetadata?: Record<string, {
    title: string;
    description: string;
    short_title: string;
    tags?: string[];
  }>;
};

const metadataChannel = (platform: string): string => ({
  xhs: "xiaohongshu",
  wxSph: "wechat_channels",
} as Record<string, string>)[platform] ?? platform;

/** Resolve once for the editor preview, field validation and submission. */
export function resolvePublishContent({ platform, title, body, edit, metadata }: {
  platform: string;
  title: string;
  body: string;
  edit?: PublishContentEdit;
  metadata?: PublishContentMetadata;
}): {
  title: string;
  body: string;
  option: Record<string, PublishOptionValue>;
  source: "shared" | "channel" | "account";
} {
  const channel = metadata?.channelMetadata?.[metadataChannel(platform)];
  const source = edit?.override ? "account" : edit?.contentSource === "shared" ? "shared" : channel ? "channel" : "shared";
  const effectiveTitle = source === "account" ? edit!.title : source === "channel" ? channel!.title.trim() || title : title;
  let effectiveBody = source === "account" ? edit!.body : source === "channel" ? channel!.description.trim() || metadata?.body || body : body;
  const option = { ...edit?.option };
  const usesShortTitle = metadataChannel(platform) === "wechat_channels";
  if (source === "channel") {
    const tags = Object.hasOwn(channel!, "tags") ? channel!.tags || [] : metadata?.tags || [];
    if (platform === "bilibili") {
      if (!Object.hasOwn(option,"tags") && (Object.hasOwn(channel!,"tags") || tags.length)) option.tags = tags.map(tag=>"#"+tag).join(" ");
    } else effectiveBody = composeTopics(effectiveBody,tags);
  }

  // An explicitly cleared field must stay empty so validation can explain it.
  if (usesShortTitle && channel && !Object.prototype.hasOwnProperty.call(option, "short_title")) {
    option.short_title = channel.short_title;
  }

  return {
    title: usesShortTitle || platform === "kuaishou" ? "" : effectiveTitle.trim(),
    body: effectiveBody.trim(),
    option,
    source,
  };
}

/** Cover precedence mirrors content preparation without mutating the draft. */
export function resolvePublishCover({ platform, individualCover, sharedCover, metadata, fallback }: {
  platform: string;
  individualCover?: string;
  sharedCover?: string;
  metadata?: PublishContentMetadata;
  fallback?: string;
}): { url: string; source: "account" | "channel" | "shared" | "video" } {
  const candidates: Array<[string | undefined, "account" | "channel" | "shared" | "video"]> = [
    [individualCover, "account"],
    [metadata?.channelCovers?.[metadataChannel(platform)], "channel"],
    [sharedCover ?? metadata?.coverDataUrl, "shared"],
    [fallback, "video"],
  ];
  for (const [candidate, source] of candidates) {
    if (candidate?.trim()) return { url: candidate.trim(), source };
  }
  return { url: "", source: "video" };
}
