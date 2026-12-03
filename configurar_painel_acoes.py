import os, json, urllib.request
channel = "1578120862307979274"
token = os.environ["DISCORD_BOT_TOKEN"]
def api(method, path, data=None):
    req = urllib.request.Request("https://discord.com/api/v10"+path, data=json.dumps(data).encode() if data is not None else None, headers={"Authorization":"Bot "+token,"Content-Type":"application/json","User-Agent":"VeteraniSetup/1.0"}, method=method)
    with urllib.request.urlopen(req, timeout=15) as r:
        return json.load(r)
me=api("GET","/users/@me")
path=f"/channels/{channel}/messages"
payload={"embeds":[{'author': {'name': 'VETERANI • Central operacional', 'icon_url': 'https://veterani.vercel.app/static/veterani-logo.png'}, 'title': 'VETERANI | REGISTRO DE AÇÕES', 'description': 'Utilize nossa central para documentar as ações realizadas no jogo.\n\n━━━━━━━━━━━━━━━━━━━━\n📋 **Registro operacional**\n👥 Identificação dos participantes\n🗃️ Arquivamento automático\n━━━━━━━━━━━━━━━━━━━━', 'color': 2392134, 'thumbnail': {'url': 'https://veterani.vercel.app/static/veterani-logo.png'}, 'footer': {'text': 'VETERANI • Central de operações'}}],"components":[{"type":1,"components":[{"type":2,"style":3,"label":"Registrar nova ação","emoji":{"name":"📋"},"custom_id":"veterani_action_open"}]}],"allowed_mentions":{"parse":[]}}
for msg in api("GET",path+"?limit=100"):
    if msg["author"]["id"]==me["id"] and any(c.get("custom_id")=="veterani_action_open" for row in msg.get("components",[]) for c in row.get("components",[])):
        api("PATCH",path+"/"+msg["id"],payload)
        print("Painel atualizado:",msg["id"])
        break
else:
    print("Painel criado:",api("POST",path,payload)["id"])
