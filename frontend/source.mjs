/** Opt-in source frontend. Python owns API, identity, database and generation lifecycle. */
import { createHash } from "node:crypto";
import { existsSync, readFileSync } from "node:fs";
import { createRequire } from "node:module";
import { basename, isAbsolute, join, normalize, sep } from "node:path";
import { createInterface } from "node:readline";

const expect = (value, message) => { if (!value) throw Error(message); };
const prefix = "/assets/";
const fixed = ["basic-image-layout.svg", "commerce-pack.svg", "long-text-video.svg"];
const mime = { js:"text/javascript; charset=utf-8", css:"text/css; charset=utf-8", svg:"image/svg+xml", png:"image/png", jpg:"image/jpeg", jpeg:"image/jpeg", webp:"image/webp", woff:"font/woff", woff2:"font/woff2" };
const location = file => prefix + basename(file.replaceAll("\\", "/"));
const digest = bytes => '"' + createHash("sha256").update(bytes).digest("hex") + '"';
const csp = "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; connect-src 'self'; img-src 'self' data: blob:; font-src 'self' data:; media-src 'self' blob: data:; worker-src 'self' blob:; object-src 'none'; base-uri 'none'; form-action 'self'";

function pickExportCondition(entry) {
  if (typeof entry === "string") return entry;
  if (!entry || typeof entry !== "object") return undefined;
  for (const key of ["browser", "import", "module", "default"]) {
    const picked = pickExportCondition(entry[key]);
    if (picked) return picked;
  }
  return undefined;
}

function resolveExternalDep(specifier, depsRoot) {
  const nmRoot = join(depsRoot, "node_modules");
  const segments = specifier.split("/");
  const pkgName = specifier.startsWith("@") ? segments.slice(0, 2).join("/") : segments[0];
  const subpath = specifier.startsWith("@") ? segments.slice(2).join("/") : segments.slice(1).join("/");
  const pkgDir = join(nmRoot, pkgName);
  const pkgJsonPath = join(pkgDir, "package.json");
  if (existsSync(pkgJsonPath)) {
    const pkg = JSON.parse(readFileSync(pkgJsonPath, "utf8"));
    let rel;
    if (subpath) {
      if (pkg.exports && typeof pkg.exports === "object") {
        rel = pickExportCondition(pkg.exports["./" + subpath]);
      }
    } else {
      if (pkg.exports && typeof pkg.exports === "object") {
        rel = typeof pkg.exports["."] === "undefined"
          ? (Object.keys(pkg.exports).some(k => k.startsWith(".")) ? undefined : pickExportCondition(pkg.exports))
          : pickExportCondition(pkg.exports["."]);
      } else if (typeof pkg.exports === "string") {
        rel = pkg.exports;
      }
      if (!rel && typeof pkg.module === "string") rel = pkg.module;
    }
    if (typeof rel === "string") {
      const candidate = join(pkgDir, rel);
      if (existsSync(candidate)) return candidate;
    }
  }
  return Bun.resolveSync(specifier, depsRoot);
}

function externalDepsPlugin(depsRoot) {
  const nmPrefix = normalize(join(depsRoot, "node_modules")) + sep;
  return {
    name: "zane-external-deps",
    setup(build) {
      build.onResolve({ filter: /^(?![./]|[A-Za-z]:[\\/]|\/)/ }, (args) => {
        if (args.path.startsWith("node:")) return undefined;
        if (args.importer && normalize(args.importer).startsWith(nmPrefix)) return undefined;
        try {
          return { path: resolveExternalDep(args.path, depsRoot) };
        } catch {
          return undefined;
        }
      });
    },
  };
}

export async function compileFrontend(root, release, privateAdmin=false, depsRoot=root) {
  expect(isAbsolute(root) && isAbsolute(depsRoot) && /^[A-Za-z0-9][A-Za-z0-9._-]{0,95}$/.test(release), "Invalid source root or release identity");
  expect(typeof privateAdmin==="boolean","Invalid frontend profile");
  const entryName=privateAdmin?"private-source-admin.tsx":"main.tsx", entryPath=join(root,"src",entryName);
  const lock=(await Bun.file(join(depsRoot,"package-lock.json")).json()).packages, resolve=createRequire(join(depsRoot,"package.json")).resolve;
  const appVersion=(await Bun.file(join(root,"package.json")).json()).version;
  for (const name of ["react","react-dom","lucide-react","scheduler"]) {
    const local=await Bun.file(resolve(name+"/package.json")).json();
    expect(local.version===lock["node_modules/"+name]?.version,"Preprovisioned frontend dependencies do not match the lock");
  }
  const sameDeps = normalize(depsRoot) === normalize(root);
  // A browser receives only transformed browser code, never TSX, a source map or a dev handler.
  const {success, outputs, metafile} = await Bun.build({
    root, entrypoints:[entryPath], target:"browser", format:"esm",
    splitting:true, minify:true, sourcemap:"none", env:"disable", metafile:true,
    ...(sameDeps ? {} : { plugins:[externalDepsPlugin(depsRoot)] }),
    publicPath:prefix, naming:{entry:"[name]-[hash].[ext]", chunk:"[name]-[hash].[ext]", asset:"[name]-[hash].[ext]"},
    define:{"process.env.NODE_ENV":'"production"', "__WORKBENCH_RELEASE__":JSON.stringify(release), "__APP_VERSION__":JSON.stringify(appVersion)},
  });
  expect(success && metafile?.outputs, "Frontend conversion failed; no fallback");
  const files = new Map(), imports = [];
  const newFile = (url, body, type, tag, immutable=false) => {
    expect(!files.has(url) && type, "Duplicate or unsupported frontend asset");
    files.set(url,{body, headers:{"content-type":type, "content-length":String(body.size), "cache-control":immutable?"public, max-age=31536000, immutable":"no-cache", etag:tag,
      "x-content-type-options":"nosniff", ...(type.startsWith("text/html")?{"content-security-policy":csp, "x-dns-prefetch-control":"off"}:{})}});
  };
  const syntax = new Bun.Transpiler({loader:"js", target:"browser"});
  for (const artifact of outputs) {
    const url=location(artifact.path), ext=url.split(".").at(-1);
    expect(artifact.kind!=="sourcemap" && /^\/assets\/[A-Za-z0-9._-]+-[A-Za-z0-9_-]{8,}\.[a-z0-9]+$/.test(url) && Object.hasOwn(mime,ext),"Unexpected frontend artifact");
    const bytes=new Uint8Array(await artifact.arrayBuffer());
    if (ext==="js" || ext==="css") {
      const code=new TextDecoder().decode(bytes);
      expect(!/(?:\/\*[#@]|\/\/[#@])\s*sourceMappingURL\s*=|\/@vite\/client|\/@react-refresh/.test(code),"A development reference reached the browser output");
      if (ext==="js") for (const ref of syntax.scanImports(code))
        if (ref.kind==="import-statement"||ref.kind==="dynamic-import") imports.push([url,ref.path]);
    }
    newFile(url,artifact,mime[ext],digest(bytes),true);
  }
  for (const [owner, specifier] of imports) {
    expect(/^(?:\/(?!\/)|\.\.?\/)/.test(specifier), "Unmapped browser module");
    const target=new URL(specifier,"http://frontend.invalid"+owner);
    expect(target.origin==="http://frontend.invalid" && files.has(target.pathname),"Missing browser module");
  }
  const graph=metafile.outputs, entry=Object.entries(graph).filter(([k,v])=>k.endsWith(".js")&&v.entryPoint?.replaceAll("\\","/").endsWith("src/"+entryName)&&v.cssBundle);
  expect(entry.length===1,"Unknown frontend entry or stylesheet");
  const [js,info]=entry[0], css=graph[info.cssBundle];
  expect(css && files.has(location(js)) && files.has(location(info.cssBundle)),"Incomplete frontend entry");
  // Current lazy styles use a subset of the entry sheet. Never silently drop new lazy-only CSS.
  const sheetInputs=o=>Object.keys(o.inputs??{}).filter(x=>x.endsWith(".css"));
  const included=new Set(sheetInputs(css));
  for(const [file,out] of Object.entries(graph))
    if(file.endsWith(".css")) expect(sheetInputs(out).every(x=>included.has(x)),"New lazy-only stylesheet needs explicit loading");
  const original=await Bun.file(join(root,"index.html")).text(), marker='<script type="module" src="/src/main.tsx"></script>';
  expect(original.split(marker).length===2 && original.split("</head>").length===2,"Unknown source HTML shell");
  const html=original.replace(marker,'<script type="module" src="'+location(js)+'"></script>')
    .replace("</head>",'<link rel="stylesheet" href="'+location(info.cssBundle)+'"></head>');
  for(const route of privateAdmin?["/admin"]:["/","/app","/admin"]) newFile(route,new Blob([html]),"text/html; charset=utf-8",digest(html));
  for(const name of fixed) {
    const bytes=new Uint8Array(await Bun.file(join(root,"public",name)).arrayBuffer());
    expect(bytes.length,"Missing fixed public asset"); newFile("/"+name,new Blob([bytes]),mime.svg,digest(bytes));
  }
  return files;
}

export async function startFrontend(env=process.env) {
  expect(Bun.version==="1.3.14" && env.NODE_ENV==="production" && env.BUN_RUNTIME_TRANSPILER_CACHE_PATH==="0","Use pinned Bun 1.3.14 in production mode with transpiler cache disabled");
  expect(!Object.keys(env).some(k=>/^(PG|ZANE_(?:QWEN_|SOURCE_SMOKE_|ADMIN_))|^(?:PYTHONPATH|HTTP_PROXY|HTTPS_PROXY|ALL_PROXY)$/i.test(k)),"Do not pass backend credentials or proxy settings to the frontend");
  const root=env.ZANE_SOURCE_ROOT, release=env.ZANE_RELEASE_ID, depsRoot=env.ZANE_DEPS_ROOT || root;
  expect(typeof root==="string" && typeof release==="string" && typeof depsRoot==="string","Missing frontend configuration");
  expect(env.ZANE_SOURCE_UI_PROFILE===undefined || env.ZANE_SOURCE_UI_PROFILE==="private-admin","Unknown frontend profile");
  if(env.ZANE_SOURCE_UI_PROFILE==="private-admin")expect(Object.keys(env).every(k=>!/^ZANE_/i.test(k)||["ZANE_SOURCE_ROOT","ZANE_RELEASE_ID","ZANE_DEPS_ROOT","ZANE_SOURCE_UI_PROFILE"].includes(k.toUpperCase())),"Private frontend received application configuration");
  const files=await compileFrontend(root,release,env.ZANE_SOURCE_UI_PROFILE==="private-admin",depsRoot);
  const server=Bun.serve({hostname:"127.0.0.1",port:0,development:false,fetch(request){
    const url=new URL(request.url), head=request.method==="HEAD";
    if(!(head||request.method==="GET"))return new Response(null,{status:405,headers:{allow:"GET, HEAD"}});
    if(url.pathname==="/frontend/ready")return new Response(head?null:JSON.stringify({component:"frontend",release,ui:env.ZANE_SOURCE_UI_PROFILE}),{headers:{"content-type":"application/json","cache-control":"no-store"}});
    const file=files.get(url.pathname);
    return file?new Response(head?null:file.body,{headers:file.headers}):new Response("Not found",{status:404,headers:{"cache-control":"no-store"}});
  },error(){return new Response("Frontend unavailable",{status:500});}});
  return server;
}

if(import.meta.main){
  try {
    const server=await startFrontend();
    const control=createInterface({input:process.stdin}); let stopping=false;
    const stop=async()=>{if(stopping)return;stopping=true;control.close();const fallback=setTimeout(()=>void server.stop(true),2500);fallback.unref();try{await server.stop(false);}finally{clearTimeout(fallback);}};
    control.on("line",line=>{if(line==="stop")void stop();});control.once("close",()=>void stop());
    process.once("SIGINT",()=>void stop());process.once("SIGTERM",()=>void stop());
    console.log(JSON.stringify({event:"ready",component:"frontend",port:server.port,release:process.env.ZANE_RELEASE_ID,ui:process.env.ZANE_SOURCE_UI_PROFILE}));
  }catch{console.error("SOURCE_FRONTEND_UNAVAILABLE");process.exitCode=1;}
}
