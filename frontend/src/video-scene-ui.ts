import type { AppMenuEntry } from "./AppChrome";
import type { ReplicaRecipe, ReplicaScenario } from "./replica-api";

export const replicaScenes: readonly ReplicaScenario[] = [
  "viral",
  "store_visit",
  "commerce",
  "walking",
  "dance",
  "omni_reference",
];
export const sceneEntries: Record<ReplicaScenario, AppMenuEntry> = {
  viral: "viral",
  store_visit: "store_replica",
  commerce: "commerce_replica",
  walking: "walking",
  dance: "dance",
  omni_reference: "omni_reference",
};
export const sceneTitles: Record<ReplicaScenario, string> = {
  viral: "爆款视频复刻",
  store_visit: "探店视频复刻",
  commerce: "带货视频复刻",
  walking: "走路口播数字人",
  dance: "模仿跳舞",
  omni_reference: "全能参考视频",
};
export const sceneDescriptions: Record<ReplicaScenario, string> = {
  viral: "拆开镜头节奏，换上自己的素材，讲清客户最关心的问题。",
  store_visit: "参考喜欢的视频，用自己的门店、人物和文案制作。",
  commerce: "参考商品展示方式，换成自己的人物、产品和台词。",
  walking: "选择背景、人物和配音，制作边走边讲的视频。",
  dance: "选择自己的形象和参考片段，模仿视频中的动作。",
  omni_reference: "组合人物、产品和场景素材，按要求制作新视频。",
};
export const sceneDefaults: Record<ReplicaScenario, ReplicaRecipe> = {
  viral: "viral_edit",
  store_visit: "reference_remake",
  commerce: "motion_replica",
  walking: "walking_presenter",
  dance: "dance_imitation",
  omni_reference: "image_reference",
};
export const scenePrimary: Record<ReplicaScenario, readonly ReplicaRecipe[]> = {
  viral: ["viral_edit", "viral_story", "viral_max"],
  store_visit: ["reference_remake", "person_swap", "background_edit"],
  commerce: ["motion_replica", "reference_remake", "product_presenter"],
  walking: ["walking_presenter"],
  dance: ["dance_imitation"],
  omni_reference: ["image_reference", "multimodal_creation", "multiref_creation"],
};
