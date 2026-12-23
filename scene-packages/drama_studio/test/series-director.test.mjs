import { expect, test } from "bun:test";
import createPackage from "../index.mjs";
import { episodeStoreKey, seriesStoreKey } from "../lib/state.mjs";
import { createMockFramework } from "./mock-framework.mjs";

test("建剧和编辑保留导演阐述；新集继承完整原文而非摘要", async () => {
  const { framework } = createMockFramework({});
  const pkg = createPackage(framework);
  const series = "走廊灯光习作";
  const treatment = "先静后动。".repeat(130);
  const genre = "悬疑惊悚 / 怪谈";
  const get = async key => (await framework.store.get(key)).value;
  const advance = (episode_no) => pkg.run({ action: "create_episode", inputs: { series, episode_no } });

  await pkg.run({ action: "create_series", inputs: {
    series, series_bible: "人物在走廊内练习走位。", genre, format_preset: "3d_manju",
    director_treatment: "  " + treatment + "  ",
  } });
  expect((await get(seriesStoreKey(series))).director_treatment).toBe(treatment);
  expect((await get("episode-state")).series[series].director_treatment).toBe(treatment.slice(0, 600));
  await pkg.run({ action: "update_series", inputs: { series, style: "柔光" } });
  await advance("1");
  expect(await get(episodeStoreKey(series, "1"))).toMatchObject({ director_treatment: treatment, genre, format_preset: "3d_manju" });

  await pkg.run({ action: "update_series", inputs: { series, director_treatment: "  保持固定机位。  " } });
  await advance("2");
  expect((await get(episodeStoreKey(series, "2"))).director_treatment).toBe("保持固定机位。");
  expect((await get("episode-state")).series[series].director_treatment).toBe("保持固定机位。");
  expect((await get(episodeStoreKey(series, "1"))).director_treatment).toBe(treatment);

  await pkg.run({ action: "update_series", inputs: { series, director_treatment: "" } });
  await advance("3");
  expect((await get(episodeStoreKey(series, "3"))).director_treatment).toBe("");
});
