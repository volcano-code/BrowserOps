"use strict";
const marketView = (() => {
  const root = document.querySelector("#market-lab");
  if (!root) return null;
  const el = (part) => document.getElementById("market-" + part);
  const names = {plan:"初始计划",revise:"检索调整",inspect:"查看商品",challenge:"资格核验",review:"分组",submit:"提交",start:"打开表单",search:"搜索",next_page:"翻页",return_results:"返回列表",open_answer:"返回表单",fill_answer:"填写结果",reference:"读取参考商品",home:"进入店铺"};
  const states = {interrupted:"已中断，可恢复",review:"提交状态待核对，已停止重试",running:"正在执行",completed:"执行完毕",failed:"执行失败。请检查四店、模型和浏览器服务。",timeout:"执行超时",cancelled:"已取消"};
  let pending = null, job = null, current = null, timer, version = 0, busy = false;
  function node(tag, text) {
    const element = document.createElement(tag);
    element.textContent = text;
    return element;
  }
  function lock(active) {
    busy = active;
    for (const name of ["question","policy","start","sample","group-sample","cross-sample","history","load","refresh"]) el(name).disabled = active;
    el("cancel").hidden = !(job && active);
  }
  function reset() {
    clearTimeout(timer);
    version++;
    pending = job = current = null;
    el("form").reset();
    el("history").replaceChildren();
    el("resume").hidden=true;
    lock(false);
    root.hidden = el("output").hidden = el("retry").hidden = el("save").hidden = true;
    for (const k of ["status","plan","steps","receipt","stats","number"]) el(k).replaceChildren();
  }
  function message(e) {
    const d = e.decision || {};
    const label = (e.kind === "model" ? "模型 · " : "") + (names[e.stage] || e.stage);
    if (e.kind === "model") {
      const text = {plan:[d.relation,d.query,d.criteria].join(" · "),revise:[d.gap,d.move,d.rewrite].filter(Boolean).join(" · "),inspect:"建议打开 " + d.selected + " 组",challenge:"认可 " + d.accepted + " / " + d.checked};
      return label + "　" + (text[e.stage] || "");
    }
    if (e.query) return label + "　店铺 " + e.shop + " · " + e.query + " · " + e.count + " 件";
    return label + (e.title ? "　" + e.title + " · €" + e.price : "");
  }
  function replay(n) {
    const events = current.events.slice(0,n);
    el("steps").replaceChildren(...events.map(e => node("li",message(e))));
    el("steps").scrollTop = el("steps").scrollHeight;
    el("number").textContent = n + " / " + current.events.length;
    const plan = events.find(e => e.kind === "model" && e.stage === "plan");
    el("plan").textContent = plan ? message(plan) : "等待模型生成计划";
  }
  function explain(r) {
    const routes = {entity:"商品实体对齐",title:"标题直判",per_model:"逐型号比价",identity:"跨店同款核对",semantic:"语义核验"};
    const reasons = {cross_store:"按标题和型号重排，交给模型复核不确定项",explicit_identifier:"按完整型号匹配",explicit_socket_and_cpu:"核对处理器型号与插槽",separate_price_minima:"分别取最低价，保留并列报价",open_constraints:"由模型复核开放条件",reference_variant:"对照参考商品与候选规格",missing_support:"直接证据不足，转交模型",unresolved_groups:"分组条件需复核"};
    const labels = {accepted:"已提交",constraint:"不满足约束",review:"未通过复核",price_or_group:"价格或分组落选"};
    const box = node("section","");
    box.className="mk-routing";
    box.append(node("strong",routes[r.route] || r.route),
      node("span",reasons[r.reason] || r.reason),
      node("p",(r.guard?"已比对型号与规格 · ":"")+"模型复核 "+r.reviewed+" 件 · 提交 "+r.details.filter(x=>x.outcome==="accepted").length+" / "+r.details.length+" 件"));
    const changes = {independent_minima:"已识别两个独立的最低价要求",excluded_substitute:"已识别排除替代品的限制"};
    if(changes[r.normalization])box.append(node("p",changes[r.normalization]));
    if(r.route==="entity"){
      box.append(node("p","初筛排除 "+r.auto_rejected+" 件 · 匹配分数按历史样本校准，仅作参考。"));
    }
    if(r.task_policy){
      const {preference,rule,added,removed}=r.task_policy;
      const modes={precision:"精确率优先",balanced:"均衡",recall:"召回率优先"};
      const rules={review:"保留复核结论",leader:"保留领先组",guarded:"严格核对",selective:"选择性补回",recover:"扩大召回",broad:"宽松筛选"};
      box.append(node("p","任务策略 · "+modes[preference]+" · "+rules[rule]+" · 补回 "+added+" 件，排除 "+removed+" 件"));
    }
    if(r.unresolved.length)box.append(node("b","缺少有效报价 · "+r.unresolved.join("、").toUpperCase()));
    if(r.details.length) {
      const list=node("details","");
      list.append(node("summary","查看逐件筛选依据"));
      for (const d of r.details) {
        const line=node("div","");
        const reason=[...d.groups.map(g=>g.toUpperCase()),...d.reasons,({unknown:"证据不足",different:"不同款",eligible:"符合条件"})[d.review] || d.review].filter(Boolean);
        line.append(node("b",labels[d.outcome]),node("span","€"+d.price+" · "+d.title));
        if(Number.isFinite(d.probability)){
          const value=(100*d.probability).toFixed(1)+"%";
          const action=d.action==="accept"?"自动保留":"模型复核";
          reason.unshift("同款估计 "+value+" · "+action);
        }
        if(reason.length)line.append(node("small",reason.join(" · ")));
        list.append(line);
      }
      box.append(list);
    }
    const relations={same:"同款",direct:"直接查找",compatible:"兼容",substitute:"替代品"};
    if (relations[r.relation])box.querySelector("strong").textContent+=" · "+relations[r.relation];
    return box;
  }
  function render(data) {
    const prior = current?.events.length || 0;
    const live = !prior || Number(el("position").value) === prior;
    current = data;
    const events = data.events;
    const done = data.status !== "running";
    lock(!done);
    el("resume").hidden=data.status!=="interrupted";
    el("status").textContent = states[data.status] + " · " + data.elapsed + " 秒" + (data.attempts>1 ? " · 第 "+data.attempts+" 次执行" : "");
    el("output").hidden = !(events.length || data.result);
    el("save").hidden = !done || !events.length;
    const shops = new Set(events.filter(e => e.stage==="search").map(e => e.shop));
    const model = events.filter(e => e.kind==="model").at(-1);
    const last = events.at(-1);
    const stats = [["店铺",shops.size+" / 4"],["浏览器动作",last?.at || 0],["模型调用",model?.calls || 0],["Token",model?.tokens || 0]];
    el("stats").replaceChildren(...stats.map(([name,value])=>{
      const item=node("span",name); item.prepend(node("b",value));return item;
    }));
    if (events.length) {
      el("position").max = events.length;
      if (live) el("position").value = events.length;
      replay(Number(el("position").value));
    }
    el("receipt").replaceChildren();
    const r=data.result;
    if (r) {
      if (r.routing) el("receipt").append(explain(r.routing));
      if (r.restored_decisions) el("receipt").append(node("p","从检查点复用了 "+r.restored_decisions+" 次模型决策"));
      const note = r.status==="abstained" ? "本次未提交商品，证据不足或没有合格候选。" : "已核对访问记录与表单回执。无标准答案，商品正确性未评分。";
      el("receipt").append(node("p",note),node("p","列表去重 "+r.observed+" 件 · 筛选后 "+r.candidates+" 件 · 打开 "+r.opened+" 件"));
      for (const offer of r.offers) {
        const card=node("article","");
        if(data.review_urls?.includes(offer.url)){
          card.append(node("strong","请复核完整型号 · 编号存在差异，可能是其他版本或附加规格。"));
        }
        card.append(node("strong","€"+offer.price+"　"+offer.title),node("code",offer.url));el("receipt").append(card);
      }
      for (const m of r.replans) el("receipt").append(node("p",(m.executed?"追加":"未追加")+" · "+m.term+" · "+m.reasons.join(" / ")));
    }
  }
  async function poll(v) {
    if(v!==version || !job)return;
    el("retry").hidden=true;
    try {
      const data=await api("/api/market/"+job);
      if(v!==version)return;
      render(data);
      if(busy)timer=setTimeout(()=>poll(v),1500);else historyList(v);
    } catch(error) {
      if(v!==version)return;
      if([403,404].includes(error.status)){reset();return;}
      el("retry").hidden=false;
      el("status").textContent="连接中断，任务可能仍在运行。";
    }
  }
  el("form").onsubmit=async event=>{
    event.preventDefault();
    if(busy || !can("agent.submit"))return;
    const v=++version;
    current=job=null;el("resume").hidden=true;
    lock(true);
    el("output").hidden=true;
    el("status").textContent="正在提交…";
    try {
      const question=el("question").value,arm=el("policy").value;
      if(!pending || pending.question!==question || pending.arm!==arm)
        pending={question,arm,request_id:crypto.randomUUID().replaceAll("-","")};
      const res=await api("/api/market",{method:"POST",body:JSON.stringify(pending)});
      if(v!==version)return;
      pending=null;job=res.id;lock(true);await poll(v);
    } catch(error){
      if(v===version){lock(false);el("status").textContent=error.message;}
    }
  };
  el("position").oninput=()=>{if(current)replay(Number(el("position").value));};
  el("retry").onclick=()=>poll(version);
  el("sample").onclick=()=>{el("question").value="Compare prices for the Asus USB-BT400 Bluetooth adapter across four shops. Submit the cheapest offer and any ties. Use only product titles and listed prices.";};
  el("group-sample").onclick=()=>{
    if(el("policy").value!=="intent41")el("policy").value="adaptive41";
    el("question").value=el("policy").value==="intent41" ?
      "Find the best price for each of MK330 and GT1030 independently, including all ties. Require exact tokens in the title. Use only product titles and listed prices as evidence." :
      "Compare both model codes MK330 and GT1030. For each model, return the cheapest offer across all four stores, including any ties. Each model code must be a whole token in the title. Use only product titles and listed prices as evidence.";
  };
  el("cross-sample").onclick=()=>{
    if(el("policy").value!=="task43")el("policy").value="entity42";
    el("question").value="Visit http://localhost:18081/product/logitech-mk330-czarna-920008533 and search all four shops. Find the identical product in other stores. Return every matching variant except the source store.";
    if(el("policy").value==="task43")el("question").value+=" Prioritize recall.";
  };
  el("cancel").onclick=async()=>{
    if(!busy || !job)return;
    const v=version;clearTimeout(timer);
    try{await api("/api/market/"+job,{method:"DELETE"});}catch(error){reportError(error);}
    if(v===version)poll(v);
  };
  el("save").onclick=()=>{
    if(!current || busy)return;
    const link=node("a","");link.download="BrowserOps-"+job+".json";
    link.href=URL.createObjectURL(new Blob([JSON.stringify(current,null,2)],{type:"application/json"}));
    link.click();setTimeout(()=>URL.revokeObjectURL(link.href),2000);
  };
  async function historyList(v) {
    try {
      const rows=await api("/api/market");
      if(v!==version)return;
      const options=rows.map(entry=>{
        const option=node("option",(states[entry.status]||entry.status)+" · "+entry.question.slice(0,52));
        option.value=entry.id;
        option.selected=entry.id===job;
        return option;
      });
      el("history").replaceChildren(...(rows.length?options:[new Option("暂无记录","")]));
      el("load").disabled=!rows.length || busy;
    } catch(error){if(v===version)reportError(error);}
  }
  el("refresh").onclick=()=>historyList(version);
  el("load").onclick=async()=>{
    const uid=el("history").value;
    if(!uid||busy)return;
    job=uid;current=null;
    const v=++version;
    await poll(v);
    if(v===version && current){
      el("question").value=current.question;
      el("policy").value=current.arm;
    }
  };
  el("resume").onclick=async()=>{
    if(!job||busy||current?.status!=="interrupted")return;
    const v=++version;
    lock(true);el("resume").hidden=true;
    try {
      await api("/api/market/"+job+"/resume",{method:"POST"});
      if(v===version){current=null;await poll(v);}
    }catch(error){if(v===version){lock(false);reportError(error);await poll(v);}}
  };
  return {reset,show:allowed=>{root.hidden=!allowed;if(allowed)historyList(version);}};
})();
