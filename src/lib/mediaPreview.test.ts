import test from "node:test";
import assert from "node:assert/strict";
import { mediaPreviewUrl, thumbUrl } from "./mediaPreview";

test("素材版本图片在正式 /media 路由上追加 ?w= 缩略图参数，非图片原样透传", () => {
  const assetMedia = "/api/v1/assets/ast-img-1/versions/2/media";
  assert.equal(mediaPreviewUrl(assetMedia, "image"), `${assetMedia}?w=512`);
  assert.equal(thumbUrl(assetMedia, 320), `${assetMedia}?w=320`);
  assert.equal(mediaPreviewUrl(assetMedia, "video"), assetMedia);
});

test("运行归档图片、输出与本地图片统一追加 ?w= 预览缩放参数，非图片与外链原样透传", () => {
  assert.equal(
    mediaPreviewUrl("/api/v1/runs/run-1/media/shot.png", "image", 512),
    "/api/v1/runs/run-1/media/shot.png?w=512",
  );
  assert.equal(
    mediaPreviewUrl("/api/workflows/runs/run-1/media/shot.png", "image", 512),
    "/api/workflows/runs/run-1/media/shot.png?w=512",
  );
  assert.equal(
    mediaPreviewUrl("/api/v1/self/runs/run-1/media/shot.png", "image", 512),
    "/api/v1/self/runs/run-1/media/shot.png?w=512",
  );
  assert.equal(
    mediaPreviewUrl("/api/v1/self/runs/run-1/output-media?outputKey=img", "image", 320),
    "/api/v1/self/runs/run-1/output-media?outputKey=img&w=320",
  );
  assert.equal(
    mediaPreviewUrl("/api/v1/runs/run-1/output-media?key=img", "image", 256),
    "/api/v1/runs/run-1/output-media?key=img&w=256",
  );
  assert.equal(
    mediaPreviewUrl("/api/v1/runs/run-1/local-media?path=a.png", "image", 320),
    "/api/v1/runs/run-1/local-media?path=a.png&w=320",
  );
  assert.equal(
    mediaPreviewUrl("/api/v1/runs/run-1/media/clip.mp4", "video", 512),
    "/api/v1/runs/run-1/media/clip.mp4",
  );
  assert.equal(
    mediaPreviewUrl("https://example.com/image.png", "image", 512),
    "https://example.com/image.png",
  );
});
