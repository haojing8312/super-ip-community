import type { ComponentProps } from "react";
import AssetImportDialog from "../production/AssetImportDialog";
import AvatarCreationDialog from "./AvatarCreationDialog";
export type { ImportKind } from "../production/AssetImportDialog";

/** All generation entry points share the same asset-creation paths. */
export default function GenerationAssetDialog({ kind, ...props }: ComponentProps<typeof AssetImportDialog>) {
  if (kind === "avatar" || kind === "avatar_image") return <AvatarCreationDialog kind={kind} {...props} />;
  return <AssetImportDialog kind={kind} {...props} />;
}
