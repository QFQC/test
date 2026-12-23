"""Authenticated terminal controls for portable backtest replay bundles."""
from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import HTMLResponse

_REPLAY_HTML = r"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>回测复现</title><style>
:root{font-family:system-ui,sans-serif;color:#182230;background:#f4f6fa}body{margin:0}header{background:#14233b;color:white;padding:18px 5vw}main{max-width:900px;margin:24px auto;padding:0 18px}
section{background:white;border:1px solid #e2e7ef;border-radius:12px;padding:20px;margin-bottom:14px}h1{font-size:20px;margin:0}h2{font-size:17px;margin:0 0 12px}
label{display:block;font-size:13px;color:#596579;margin:10px 0 5px}input,button{font:inherit;border:1px solid #cbd3df;border-radius:7px;padding:10px}input{width:100%;box-sizing:border-box}
button{cursor:pointer;background:#175cd3;color:white;border:0;margin-top:12px}button:disabled{opacity:.5;cursor:wait}.muted{color:#697586;font-size:13px}.error{color:#b42318;white-space:pre-wrap}pre{white-space:pre-wrap;overflow-wrap:anywhere;background:#f7f9fc;padding:12px;border-radius:8px}
a{color:#175cd3}
</style></head><body><header><h1>Stock1 · 回测可移植复现</h1></header><main>
<section><h2>导出来源回测</h2><label for="run">本人回测任务 ID</label><input id="run" maxlength="80" placeholder="输入本人已完成的 run_id">
<p class="muted">导出包含执行配置、策略/引擎源码指纹、构建提交、Python 与依赖版本、行情数据指纹、质量证据及经 SHA-256 校验的外部输入 CSV。未具备完整证据的封套不会被允许重新执行。</p>
<button id="export">下载复现 ZIP</button></section>
<section><h2>导入并实际重新执行</h2><label for="bundle">选择复现 ZIP</label><input id="bundle" type="file" accept=".zip,application/zip">
<p class="muted">导入会校验归档结构、文件摘要、来源环境与当前环境；随后实际重新运行回测，并比较数据指纹、质量证据和核心绩效指标。环境或证据不匹配时拒绝执行，结果不等价时明确标记 mismatch。</p>
<button id="replay">导入并重新执行</button><p id="message" class="error"></p><pre id="result" hidden></pre></section>
<p><a href="/strategies/rule-builder">返回策略实验室</a></p>
</main><script>
const $=id=>document.getElementById(id);
$("export").addEventListener("click",async()=>{const id=$("run").value.trim();if(!id){$("message").textContent="请输入回测任务 ID";return}const button=$("export");button.disabled=true;try{const response=await fetch("/api/v1/backtests/runs/"+encodeURIComponent(id)+"/replay-bundle",{credentials:"same-origin"});if(!response.ok){let detail="复现包导出失败";try{detail=(await response.json()).detail||detail}catch{}throw new Error(detail)}const blob=await response.blob(),url=URL.createObjectURL(blob),link=document.createElement("a");link.href=url;link.download="backtest-"+id+"-replay.zip";link.click();URL.revokeObjectURL(url);$("message").textContent="复现包已生成并下载"}catch(error){$("message").textContent=error.message}finally{button.disabled=false}});
$("replay").addEventListener("click",async()=>{const file=$("bundle").files[0];if(!file){$("message").textContent="请选择复现 ZIP";return}const button=$("replay");button.disabled=true;$("result").hidden=true;try{const response=await fetch("/api/v1/backtests/replay/import",{method:"POST",credentials:"same-origin",headers:{"Content-Type":"application/zip"},body:file});let data={};try{data=await response.json()}catch{}if(!response.ok)throw new Error(data.detail||"复现执行失败");$("result").textContent=JSON.stringify(data,null,2);$("result").hidden=false;$("message").textContent=data.equivalence==="matched"?"重新执行完成：核心结果与来源一致":"重新执行完成，但结果与来源不等价（mismatch），请检查指纹和差异"}catch(error){$("message").textContent=error.message}finally{button.disabled=false}});
</script></body></html>"""


def build_router(user_dependency):
    router = APIRouter(dependencies=[Depends(user_dependency)])

    @router.get("/backtests/replay", response_class=HTMLResponse)
    def backtest_replay_page(user=Depends(user_dependency)):
        if not isinstance(user, dict) or not user.get("id"):
            raise HTTPException(status_code=401, detail="回测复现需要登录账户")
        return HTMLResponse(_REPLAY_HTML)

    return router
