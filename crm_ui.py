"""Escaped server-rendered CRM UI. No external scripts or assets."""
from collections import defaultdict
from datetime import date
from html import escape
from clientflow import STAGES, PAYMENTS, money
from crm import PRIORITIES, CHANNELS, TASK_TYPES, ACTIVE_STAGES, filter_jobs, overdue

SORTS = {"newest":"Newest first","deadline":"Deadline","priority":"Priority","title":"Title"}
DEADLINES = {"":"Any deadline","overdue":"Overdue","today":"Due today"}

def e(value):
    return escape(str(value),quote=True)

def select(name,label,choices,selected="",required=True):
    entries = choices.items() if isinstance(choices,dict) else [(x,x) for x in choices]
    opts = "".join(f'<option value="{e(key)}"{" selected" if key==selected else ""}>{e(text)}</option>' for key,text in entries)
    return f'<label>{e(label)}<select name="{name}"{" required" if required else ""}>{opts}</select></label>'

def input_field(name,label,value="",kind="text",limit=120,required=False,more=""):
    return f'<label>{e(label)}<input name="{name}" type="{kind}" value="{e(value)}" maxlength="{limit}"{" required" if required else ""} {more}></label>'

def textarea(name,label,value="",required=False):
    return f'<label>{e(label)}<textarea name="{name}" rows="3" maxlength="1000"{" required" if required else ""}>{e(value)}</textarea></label>'

def hidden(name,value):
    return f'<input type="hidden" name="{name}" value="{e(value)}">'

def form(path,content,button,token,cls=""):
    return f'<form class="{cls}" action="{path}" method="post">{hidden("csrf",token)}{content}<button type="submit">{e(button)}</button></form>'

def disclosure(summary,body):
    return f'<details><summary>{e(summary)}</summary><div class="detail-body">{body}</div></details>'

def notes(value):
    return f'<p class="notes">{e(value)}</p>' if value else ""

def client_fields(record=None):
    c = record or {}
    return (input_field("name","Client name",c.get("name",""),required=True)
            + input_field("company","Company",c.get("company",""))
            + input_field("contact","Contact / reference",c.get("contact",""),limit=200)
            + input_field("email","Email",c.get("email",""),kind="email",limit=254)
            + input_field("phone","Phone",c.get("phone",""),kind="tel",limit=64)
            + textarea("notes","Client notes",c.get("notes","")))

def job_fields(record=None):
    j = record or {}
    amount = j.get("amount",0)
    return (input_field("title","Project title",j.get("title",""),limit=160,required=True)
            + input_field("amount","Estimated amount (EUR)",f"{amount//100}.{amount%100:02d}",kind="number",required=True,
                          more='min="0" max="99999999.99" step="0.01"')
            + input_field("due_date","Deadline",j.get("due_date",""),kind="date")
            + select("priority","Priority",PRIORITIES,j.get("priority","Normal"))
            + textarea("notes","Project notes",j.get("notes","")))

def parse_filters(query):
    from urllib.parse import parse_qs
    if len(query)>2000:
        raise ValueError("Search query is too long.")
    params = parse_qs(query,keep_blank_values=True,max_num_fields=8,errors="strict")
    if any(len(v)!=1 for v in params.values()):
        raise ValueError("Duplicate search filter.")
    q = params.get("q",[""])[0].strip()
    if len(q)>120:
        raise ValueError("Search must be 120 characters or fewer.")
    result = {"q":q}
    for key,allowed,default in (("stage",("",*STAGES),""),("priority",("",*PRIORITIES),""),
            ("due",tuple(DEADLINES),""),("sort",tuple(SORTS),"newest")):
        val = params.get(key,[default])[0]
        if val not in allowed:
            raise ValueError("Invalid search filter.")
        result[key]=val
    return result

def render_crm(clients,jobs,interactions,tasks,token,can_write,filters=None,today=None):
    filters = filters or parse_filters("")
    today = today or date.today().isoformat()
    clients,jobs,interactions,tasks = ([dict(r) for r in rows] for rows in (clients,jobs,interactions,tasks))
    client_history, job_tasks = defaultdict(list), defaultdict(list)
    for i in interactions:
        client_history[i["client_id"]].append(i)
    for t in tasks:
        job_tasks[t["job_id"]].append(t)
    active_ids = {j["id"] for j in jobs if j["stage"] in ACTIVE_STAGES}
    late_tasks = sum(not t["completed"] and t["job_id"] in active_ids and bool(t["due_date"]) and t["due_date"]<today for t in tasks)
    late_jobs = sum(overdue(j,today) for j in jobs)
    today_jobs = sum(j["id"] in active_ids and j.get("due_date")==today for j in jobs)
    # Match client profile fields as well as project title/notes, then apply
    # pipeline filters independently of the directory.
    q=filters["q"].casefold()
    matching_clients={c["id"] for c in clients if q and any(q in str(c.get(k,"")).casefold()
        for k in ("name","company","contact","email","phone","notes"))}
    client_index={c["id"]:c for c in clients}
    searchable=[]
    for j in jobs:
        c=client_index.get(j["client_id"],{})
        searchable.append(dict(j,client_search=" ".join(str(c.get(k,"")) for k in ("company","email","phone","contact","notes"))))
    visible = filter_jobs(searchable,**filters,today=today)
    filter_form = ('<form class="filters" action="/" method="get">'
        +input_field("q","Search clients or projects",filters["q"])
        +select("stage","Stage",{"":"All stages",**{s:s for s in STAGES}},filters["stage"],False)
        +select("priority","Priority",{"":"All priorities",**{p:p for p in PRIORITIES}},filters["priority"],False)
        +select("due","Deadline",DEADLINES,filters["due"],False)
        +select("sort","Sort projects",SORTS,filters["sort"])
        +'<div class="filter-actions"><button>Apply</button><a class="quiet" href="/#pipeline">Clear</a></div></form>')
    creation = ""
    if can_write:
        new_client = disclosure("Add client",form("/clients",client_fields(),"Create client",token))
        client_opts = {str(c["id"]):c["name"] for c in clients}
        new_job = disclosure("Add project",form("/jobs",select("client_id","Client",client_opts)+job_fields(),"Create project",token)) if clients else '<p>Create a client before adding a project.</p>'
        creation = f'<div class="forms create-bar"><section>{new_client}</section><section>{new_job}</section></div>'
    cards = defaultdict(list)
    for j in visible:
        jid = j["id"]
        jtasks = job_tasks[jid]
        closed = sum(t["completed"] for t in jtasks)
        is_late = overdue(j,today)
        due = j.get("due_date") or "No deadline"
        due_label = ("Overdue · " if is_late else "") + due
        priority = j.get("priority","Normal")
        task_rows = []
        for t in jtasks:
            tid = t["id"]
            late = (not t["completed"] and jid in active_ids and t["due_date"] and t["due_date"]<today)
            toggle = (form("/task-status",hidden("id",tid)+hidden("completed",0 if t["completed"] else 1),
                           "Reopen" if t["completed"] else "Complete",token,"compact") if can_write else "")
            task_rows.append(f'<li class="task-row"><span><strong>{e(t["title"])}</strong><small>{e(t["kind"])} · {"Done" if t["completed"] else "Open"}{(" · "+e(t["due_date"])) if t["due_date"] else ""}{" · Overdue" if late else ""}</small></span>{toggle}</li>')
        task_form = ""
        status_form = ""
        edit_form = ""
        if can_write:
            task_form = form("/tasks",hidden("job_id",jid)+input_field("title","Task / milestone",limit=160,required=True)
                             +select("kind","Type",TASK_TYPES,"Task")+input_field("due_date","Due date",kind="date"),"Add task",token)
            status_form = form("/update",hidden("id",jid)+select("stage","Move to",STAGES,j["stage"])
                               +select("payment","Payment",PAYMENTS,j["payment"]),"Save status",token)
            edit_form = disclosure("Edit project",form("/edit-job",hidden("id",jid)+job_fields(j),"Save project",token))
        content = (notes(j.get("notes","")) + f'<h4>Tasks & milestones · {closed}/{len(jtasks)}</h4><ul class="tasks">{"".join(task_rows) or "<li>No tasks yet.</li>"}</ul>'
                   + (disclosure("Add task or milestone",task_form) if task_form else "") + edit_form)
        cards[j["stage"]].append(f'<article class="project" id="job-{jid}"><div class="project-head"><span class="priority priority-{e(priority.lower())}">{e(priority)}</span><small>{e(j["payment"])}</small></div><h3>{e(j["title"])}</h3><p class="client-name">{e(j["client_name"])}</p><strong class="project-amount">{money(j["amount"])}</strong><p class="deadline{" late" if is_late else ""}">{e(due_label)}</p><p class="progress-label">{closed} of {len(jtasks)} tasks complete</p><progress value="{closed}" max="{max(len(jtasks),1)}" aria-label="Task completion"></progress>{status_form}{disclosure("Project details",content)}</article>')
    stage_list = [filters["stage"]] if filters["stage"] else STAGES
    columns = "".join(f'<section class="lane"><div class="lane-heading"><h3>{e(stage)}</h3><span>{len(cards[stage])}</span></div>{"".join(cards[stage]) or "<p class=empty>No projects</p>"}</section>' for stage in stage_list)
    query=filters["q"].casefold()
    visible_client_ids = {j["client_id"] for j in visible}
    directory=[]
    for c in clients:
        if query and c["id"] not in visible_client_ids and c["id"] not in matching_clients:
            continue
        cid=c["id"]
        history=client_history[cid]
        contact_html="".join(f'<div><small>{e(label)}</small><p>{e(c[k])}</p></div>' for k,label in (("company","Company"),("email","Email"),("phone","Phone"),("contact","Contact")) if c.get(k))
        entries="".join(f'<li><small>{e(i["occurred_on"])} · {e(i["channel"])} · {e(i["username"])}</small>{notes(i["body"])}</li>' for i in history)
        related="".join(f'<li>{e(j["title"])} · {e(j["stage"])}</li>' for j in jobs if j["client_id"]==cid)
        actions=""
        if can_write:
            interaction=form("/interactions",hidden("client_id",cid)+select("channel","Channel",CHANNELS,"Note")
                             +input_field("occurred_on","Interaction date",today,"date",required=True)+textarea("body","Summary",required=True),"Log interaction",token)
            actions=disclosure("Edit profile",form("/edit-client",hidden("id",cid)+client_fields(c),"Save client",token))+disclosure("Log interaction",interaction)
        directory.append(f'<article class="profile"><h3>{e(c["name"])}</h3><div class="profile-meta">{contact_html or "<small>No contact details yet.</small>"}</div>{notes(c.get("notes",""))}<div class="profile-counts"><span>{sum(j["client_id"]==cid for j in jobs)} projects</span><span>{len(history)} interactions</span></div>{disclosure("Projects & interaction history",f"<h4>Projects</h4><ul>{related or '<li>No projects yet.</li>'}</ul><h4>Interactions</h4><ul class=history>{entries or '<li>No interactions recorded.</li>'}</ul>")}{actions}</article>')
    nav='<nav class="section-nav" aria-label="Workspace sections"><a href="#pipeline">Pipeline</a><a href="#directory">Clients</a><a href="#account">Account</a></nav>'
    return f"""{nav}<div class="deadline-metrics"><span><b>{late_jobs}</b> overdue projects</span><span><b>{today_jobs}</b> due today</span><span><b>{late_tasks}</b> overdue tasks</span></div>
    {creation}<section class="board-section" id="pipeline"><div class="section-head"><h2>Project pipeline</h2><small>{len(visible)} of {len(jobs)} projects</small></div>
    {filter_form}<div class="kanban" tabindex="0" aria-label="Project stages">{columns}</div></section>
    <section class="directory-section" id="directory"><div class="section-head"><h2>Client directory</h2><small>{len(directory)} of {len(clients)} clients</small></div>
    <div class="profiles">{''.join(directory) or '<p>No matching clients.</p>'}</div></section>"""
