import type { SyntheticEvent } from "react";

/** A comparison shares playback within its own group; ordinary previews play alone. */
export function pauseOtherVideoPreviews(event: SyntheticEvent<HTMLElement>) {
  const playing = event.target;
  if (!(playing instanceof HTMLVideoElement)) return;
  const group = playing.closest("[data-video-comparison-group]");
  for (const video of event.currentTarget.querySelectorAll("video")) {
    if (video !== playing && (!group || video.closest("[data-video-comparison-group]") !== group)) {
      video.pause();
    }
  }
}
