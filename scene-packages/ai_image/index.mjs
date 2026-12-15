/**
 * 生图场景包：一个描述（可选参考图）→ 一次 gpt-image 出图。
 *
 * 这是原来「配置型场景包 ai_image」的代码化版本：原来靠管理端配置 items/bindings，
 * 现在这一步由代码直接写清楚——读 prompt/images，调执行场景，等它跑完，把出图结果带回来。
 *
 * 场景与版本不写死在代码里：由 package.json 的 executor 或管理端配置决定，
 * 包只能用配置好的那个场景（框架会拦 PACKAGE_EXECUTOR_MISMATCH）。
 */
export default function createPackage(framework) {
  return {
    async run({ inputs, log, runId }) {
      const prompt = typeof inputs.prompt === "string" ? inputs.prompt.trim() : "";
      if (!prompt) throw new Error("描述不能为空");

      const images = Array.isArray(inputs.images) ? inputs.images.filter(Boolean) : [];
      log("info", "生图开始", { promptLength: prompt.length, imageCount: images.length });

      // 只把场景契约里存在的字段递进去：没传参考图就不要带空数组，
      // 免得场景把它当成「上传了 0 张图」而不是「没有参考图」。
      const sceneInputs = {
        provider: "auto", prompt, mp: "1", ratio: "1:1 (Square)", model: "gpt-image-2.6-sunburst",
        ...(images.length ? { images } : {}),
      };
      const finished = await framework.scenes.run({
        inputValues: sceneInputs,
        title: prompt.slice(0, 20),
      });
      log("info", "已取得出图运行终态", { sceneRunId: finished.runId });
      if (finished.status !== "completed") {
        throw new Error("出图未完成：" + (finished.error || finished.status));
      }

      const { outputs } = finished;
      // 场景产出的类型是 image_list（不是 image）：按 type === "image" 过滤会一张都取不到，
      // 表现就是「跑完了但没有图」。这里认列表类型，同时兼容单值。
      const images2 = (outputs || []).flatMap(item => {
        if (!item) return [];
        const isImage = item.type === "image_list" || item.type === "image";
        if (!isImage) return [];
        const value = item.value;
        const list = Array.isArray(value) ? value : [value];
        return list.flatMap(entry => {
          if (typeof entry === "string") return [entry];
          if (entry && typeof entry === "object" && typeof entry.url === "string") return [entry.url];
          return [];
        });
      });
      if (!images2.length) throw new Error("出图完成但没有已归档图片");
      log("info", "出图完成", { sceneRunId: finished.runId, imageCount: images2.length });

      return {
        outputs: {
          result: images2,
          sceneRunId: finished.runId,
          packageRunId: runId,
        },
      };
    },
  };
}
