import { describe, expect, test } from "bun:test";
import { evaluateStoryCraft } from "../lib/narrative.mjs";

const REAL_STORY = [
  "钱广发踢翻木箱，铜钉滚桶边，赖掉两千工钱。",
  "老杜蹲下，从桶边捞起一枚铜钉擦净。",
  "前一夜，钱广发叫人用胶粘裂碗。",
  "老杜在灶边蹲着，从头到尾一直看着。",
  "老杜开口，锔瓷只用铜钉，不使一滴胶。",
  "胶碗过冷水不漏，遇滚水就散开。",
  "钱广发舀起一瓢冷水，泼进那只胶碗。",
  "碗里水晃了两圈，却一滴也没漏。",
  "伙计哄笑起来，钱广发把白毛巾甩上肩。",
  "他指着院门，逼老杜收拾东西走人。",
  "老杜从十二只寿碗里，端下锔好的那只。",
  "两条干白布铺上木案，胶碗与锔钉碗各压一条。",
  "老杜放话，胶碗浇裂，两千照付，箱子扶起。",
  "胶碗不裂，他分文不取，转身就走。",
  "钱广发磕了两下胶碗，点了头，催伙计烧水。",
  "老杜走到灶前，把滚水瓢举到碗口上方。",
  "直到滚水浇下，胶碗才脱开散成几瓣。",
  "碎瓷落在案上，垫碗白布湿透一大片。",
  "没想到锔钉碗盛满滚水，铜钉直冒热气。",
  "老杜抽起那条白布，底下干爽洁白。",
  "哄笑的伙计看直了眼，拍桌叫好。",
  "钱广发涨红了脸，说胶碗装凉菜照样能用。",
  "话音刚落，他伸手去抓那条湿布。",
  "寿碗的主人秦老太上前，一把按住他的手。",
  "她放话，寿宴只用锔钉碗，两千不能少。",
  "钱广发掏出两千块，一张张数给老杜。",
  "他蹲到泔水桶边，把铜钉捡回木盒。",
  "他扶起工具箱拍掉灰，推到老杜面前。",
  "老杜擦净手拉钻，放回箱里收好。",
  "没有金刚钻，别揽瓷器活。",
].join("\n");

const NEGATIVE_SENTENCES = [
  "大家你看看我，我看看你，谁也没先开口。",
  "这事说起来绕，听着的人心里都发沉。",
  "她低头站着，很久都没吱声。",
];

describe("narrativeAudit Chinese numeral and everyday object compatibility", () => {
  test("real 30-line oral script produces neither WEAK_HOOK nor LOW_CONCRETE_DETAIL and keeps grade", () => {
    const audit = evaluateStoryCraft({
      story: REAL_STORY,
      hookLine: "钱广发一脚踢翻老杜的工具箱，铜锔钉滚到泔水桶边，两千工钱他一分不给。",
      twistOrInsight: "冷水泼胶碗不漏让老板得意，滚水一浇胶碗当场散架、垫布湿透，锔钉碗盛满滚水底下垫布却干爽无损。",
      takeaway: "没有金刚钻，别揽瓷器活。",
      payoffLine: "钱广发当众掏出两千数给老杜，蹲回泔水桶边把铜锔钉一颗颗捡回木盒、扶起工具箱推还。",
      storyTrack: "modern_fable",
      frameCount: 23,
    });
    const codes = audit.issues.map((it) => it.code);
    expect(codes).not.toContain("WEAK_HOOK");
    expect(codes).not.toContain("LOW_CONCRETE_DETAIL");
    expect(audit.passed).toBe(true);
    expect(audit.score).toBeGreaterThanOrEqual(80);
  });

  test("natural Chinese money phrasing counts as hook signal", () => {
    for (const phrase of ["两千工钱", "两千块钱", "两千块", "一万工钱"]) {
      const firstLine = `他张口就要${phrase}，少一分都不行。`;
      const audit = evaluateStoryCraft({
        story: `${firstLine}\n${Array.from({ length: 4 }, () => "大家伙儿心里都不痛快，谁也不肯多说。").join("\n")}`,
        hookLine: firstLine,
        twistOrInsight: "原来另有隐情。",
        takeaway: "做人留余地。",
        storyTrack: "modern_fable",
      });
      expect(audit.issues.map((it) => it.code), phrase).not.toContain("WEAK_HOOK");
    }
  });

  test("Chinese numeral quantities and everyday object nouns count as concrete detail", () => {
    for (const phrase of ["十二只", "一枚", "两千块", "两千工钱", "三条", "五张", "木箱", "铜钉", "手拉钻"]) {
      const lead = `${phrase}摆在眼前，人人看了都沉默。`;
      const filler = Array.from({ length: 5 }, () => "大家伙儿心里都不痛快，谁也不肯多说。").join("\n");
      const audit = evaluateStoryCraft({
        story: `${lead}\n${filler}`,
        hookLine: "他当面立下规矩，谁赖账谁就滚蛋。",
        twistOrInsight: "直到最后才发现另有隐情。",
        takeaway: "做人留余地。",
        storyTrack: "modern_fable",
      });
      expect(audit.issues.map((it) => it.code), phrase).not.toContain("LOW_CONCRETE_DETAIL");
    }
  });

  test("abstract negatives still trigger both WEAK_HOOK and LOW_CONCRETE_DETAIL", () => {
    for (const sentence of NEGATIVE_SENTENCES) {
      const single = evaluateStoryCraft({ story: sentence, storyTrack: "modern_fable" });
      expect(single.issues.map((it) => it.code), sentence).toContain("WEAK_HOOK");

      const full = evaluateStoryCraft({
        story: Array.from({ length: 5 }, () => sentence).join("\n"),
        hookLine: sentence,
        twistOrInsight: "想不出什么结果。",
        takeaway: "日子还得继续过。",
        storyTrack: "modern_fable",
      });
      const codes = full.issues.map((it) => it.code);
      expect(codes, sentence).toContain("WEAK_HOOK");
      expect(codes, sentence).toContain("LOW_CONCRETE_DETAIL");
      expect(full.passed).toBe(false);
    }
  });

  test("colloquial 一块儿 meaning together is not mistaken for a quantity", () => {
    const audit = evaluateStoryCraft({
      story: Array.from({ length: 5 }, () => "大伙儿一块儿坐着闲聊，谁也不肯先表态。").join("\n"),
      hookLine: "大伙儿一块儿坐着闲聊，谁也不肯先表态。",
      storyTrack: "modern_fable",
    });
    expect(audit.issues.map((it) => it.code)).toContain("LOW_CONCRETE_DETAIL");
  });
});
