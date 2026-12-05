"""
All-in-one Discord bot v2 (discord.py 2.3+) — "/" and "." both work.
Files: bot.py + messages.py (same folder).
  pip install -U discord.py
  DISCORD_TOKEN=... python bot.py
Enable Server Members + Message Content intents in the Developer Portal.
"""
import os, re, json, time, random, asyncio, traceback, datetime as dt
from collections import defaultdict, deque
from typing import Literal, Optional

import discord
from discord.ext import commands, tasks

import messages as msgs

TOKEN = os.getenv("DISCORD_TOKEN", "PASTE_TOKEN_HERE")
DATA_FILE = "data.json"

# ───────────────────────── storage ─────────────────────────
DEFAULT = dict(
    ch={}, theme="classic", custom_msgs={}, dm=False, modrole=None,
    automod=dict(links=False, spam=False, mentions=False, badwords=False), badwords=[],
    ticket=dict(category=None, role=None, n=0), vc=dict(create=None),
    sticky={}, rr={}, xp={}, rewards={}, warns={}, afk={}, tempvc={}, vcreq=[],
    cases=[],
)


class Store:
    def __init__(self):
        try:
            with open(DATA_FILE) as f:
                self.data = json.load(f)
        except Exception:
            self.data = {}

    def g(self, gid):
        g = self.data.setdefault(str(gid), {})
        for k, v in DEFAULT.items():
            if k not in g:
                g[k] = json.loads(json.dumps(v))
        return g

    def save(self):
        tmp = DATA_FILE + ".tmp"
        with open(tmp, "w") as f:
            json.dump(self.data, f)
        os.replace(tmp, DATA_FILE)


db = Store()
intents = discord.Intents.default()
intents.members = True
intents.message_content = True
bot = commands.Bot(command_prefix=commands.when_mentioned_or("."), intents=intents,
                   help_command=None, case_insensitive=True)
NOPING = discord.AllowedMentions(everyone=False, roles=False)


# ───────────────────────── message helpers ─────────────────────────
def T(guild, key, **kw):
    """Themed message: custom override > random themed variant."""
    g = db.g(guild.id)
    text = g["custom_msgs"].get(key) or msgs.pick(g["theme"], key)
    try:
        return text.format_map(msgs.Safe(kw))
    except Exception:
        return text


def themed_embed(guild, title=None, desc=None):
    th = db.g(guild.id)["theme"]
    e = discord.Embed(title=title, description=desc, color=msgs.color(th), timestamp=discord.utils.utcnow())
    e.set_footer(text=msgs.footer(th))
    return e


async def done(ctx, text, **kw):
    if ctx.interaction:
        return await ctx.send(text, ephemeral=True, allowed_mentions=NOPING, **kw)
    return await ctx.send(text, delete_after=8, allowed_mentions=NOPING, **kw)


async def send_ch(guild, key, **kw):
    cid = db.g(guild.id)["ch"].get(key)
    ch = guild.get_channel(int(cid)) if cid else None
    if ch:
        try:
            return await ch.send(**kw)
        except discord.HTTPException:
            pass


async def case(guild, action, mod, target, reason=None, color=None):
    """Create a numbered moderation case and post it to the modlog."""
    g = db.g(guild.id)
    n = len(g["cases"]) + 1
    g["cases"].append({"id": n, "a": action, "mod": mod.id if mod else None, "u": target.id,
                       "r": str(reason)[:500] if reason else None, "t": int(time.time())})
    e = themed_embed(guild, f"Case #{n} • {action}")
    if color:
        e.color = color
    e.add_field(name="User", value=f"{target} (`{target.id}`)")
    if mod:
        e.add_field(name="Moderator", value=mod.mention)
    if reason:
        e.add_field(name="Reason", value=str(reason)[:1000], inline=False)
    await send_ch(guild, "modlog", embed=e)
    return n


async def try_dm(guild, user, text):
    if db.g(guild.id)["dm"]:
        try:
            await user.send(text)
        except discord.HTTPException:
            pass


def can_act(ctx, target):
    if not isinstance(target, discord.Member):
        return True
    if target == ctx.guild.owner or target == ctx.author:
        return False
    if ctx.author != ctx.guild.owner and target.top_role >= ctx.author.top_role:
        return False
    return target.top_role < ctx.guild.me.top_role


def parse_dur(s):
    m = re.fullmatch(r"(\d+)([smhdw])", s.lower().strip())
    if not m:
        return None
    secs = int(m[1]) * {"s": 1, "m": 60, "h": 3600, "d": 86400, "w": 604800}[m[2]]
    return dt.timedelta(seconds=min(secs, 28 * 86400))


@bot.check
async def guild_only(ctx):
    return ctx.guild is not None


# ───────────────────────── lifecycle / errors ─────────────────────────
@bot.event
async def setup_hook():
    bot.add_view(TicketPanel())
    bot.add_view(CloseView())
    autosave.start()
    await bot.tree.sync()


@tasks.loop(seconds=30)
async def autosave():
    db.save()


@bot.event
async def on_ready():
    await bot.change_presence(activity=discord.Activity(type=discord.ActivityType.watching,
                                                        name=".help | /help"))
    print(f"Logged in as {bot} ({bot.user.id})")


@bot.event
async def on_command_error(ctx, err):
    err = getattr(err, "original", err)
    if isinstance(err, commands.CommandNotFound) or isinstance(err, commands.CheckFailure) \
            and not isinstance(err, commands.MissingPermissions):
        return
    if isinstance(err, commands.MissingPermissions):
        msg = T(ctx.guild, "no_perm")
    elif isinstance(err, commands.MissingRequiredArgument):
        msg = T(ctx.guild, "missing_arg", param=err.param.name,
                usage=f".{ctx.command.qualified_name} {ctx.command.signature}")
    elif isinstance(err, commands.CommandOnCooldown):
        msg = T(ctx.guild, "cooldown", secs=int(err.retry_after))
    elif isinstance(err, (commands.BadArgument, commands.BadLiteralArgument, commands.BadUnionArgument)):
        msg = T(ctx.guild, "bad_arg")
    elif isinstance(err, discord.Forbidden):
        msg = T(ctx.guild, "bot_perm")
    else:
        traceback.print_exception(type(err), err, err.__traceback__)
        msg = T(ctx.guild, "error")
    try:
        await done(ctx, msg)
    except discord.HTTPException:
        pass


# ───────────────────────── automod ─────────────────────────
LINK_RE = re.compile(r"(https?://|discord\.gg/|discord\.com/invite/)", re.I)
spam_log = defaultdict(lambda: deque(maxlen=6))


async def automod(msg):
    g = db.g(msg.guild.id)
    a = g["automod"]
    if not any(a.values()) or msg.author.guild_permissions.manage_messages:
        return False
    key = None
    low = msg.content.lower()
    if a["links"] and LINK_RE.search(msg.content):
        key = "am_links"
    elif a["badwords"] and any(re.search(rf"\b{re.escape(w)}\b", low) for w in g["badwords"]):
        key = "am_badwords"
    elif a["mentions"] and len(msg.mentions) + len(msg.role_mentions) >= 5:
        key = "am_mentions"
    elif a["spam"]:
        dq = spam_log[(msg.guild.id, msg.author.id)]
        now = time.time()
        dq.append(now)
        if len(dq) >= 5 and now - dq[0] < 5:
            dq.clear()
            key = "am_spam"
            try:
                await msg.author.timeout(dt.timedelta(minutes=5), reason="Automod: spam")
            except discord.HTTPException:
                pass
    if not key:
        return False
    try:
        await msg.delete()
    except discord.HTTPException:
        pass
    await msg.channel.send(T(msg.guild, key, user=msg.author.mention), delete_after=5)
    await case(msg.guild, f"Automod ({key[3:]})", None, msg.author, msg.content[:300], 0xE74C3C)
    return True


# ───────────────────────── xp ─────────────────────────
xp_cd = {}


def need(lvl):
    return 10 * lvl * lvl + 100 * lvl + 200


async def give_xp(msg):
    key = (msg.guild.id, msg.author.id)
    now = time.time()
    if now - xp_cd.get(key, 0) < 60:
        return
    xp_cd[key] = now
    g = db.g(msg.guild.id)
    u = g["xp"].setdefault(str(msg.author.id), {"xp": 0, "lvl": 0, "msgs": 0})
    u["xp"] += random.randint(10, 20)
    u["msgs"] += 1
    up = False
    while u["xp"] >= need(u["lvl"]):
        u["xp"] -= need(u["lvl"])
        u["lvl"] += 1
        up = True
    if not up:
        return
    for lvl, rid in g["rewards"].items():
        role = msg.guild.get_role(rid)
        if role and u["lvl"] >= int(lvl) and role not in msg.author.roles:
            try:
                await msg.author.add_roles(role, reason="Level reward")
            except discord.HTTPException:
                pass
    title = msgs.rank_title(g["theme"], u["lvl"])
    await send_ch(msg.guild, "xp", content=T(msg.guild, "levelup", user=msg.author.mention,
                                             level=u["lvl"], title=title))


# ───────────────────────── on_message ─────────────────────────
@bot.event
async def on_message(msg):
    if msg.author.bot or not msg.guild:
        return
    if await automod(msg):
        return
    g = db.g(msg.guild.id)
    ctx = await bot.get_context(msg)
    is_afk_cmd = ctx.command is not None and ctx.command.name == "afk"
    uid = str(msg.author.id)
    if uid in g["afk"] and not is_afk_cmd:
        g["afk"].pop(uid)
        await msg.channel.send(T(msg.guild, "afk_back", user=msg.author.mention), delete_after=5)
    for m in msg.mentions:
        a = g["afk"].get(str(m.id))
        if a and m != msg.author:
            await msg.channel.send(T(msg.guild, "afk_mention", user=m.display_name, reason=a["r"],
                                     since=f"<t:{int(a['t'])}:R>"),
                                   delete_after=8, allowed_mentions=NOPING)
    await give_xp(msg)
    await bot.process_commands(msg)

    s = g["sticky"].get(str(msg.channel.id))
    if s:
        await asyncio.sleep(1)
        try:
            if s.get("last"):
                old = await msg.channel.fetch_message(s["last"])
                await old.delete()
        except discord.HTTPException:
            pass
        new = await msg.channel.send(f"📌 {s['text']}", allowed_mentions=NOPING)
        s["last"] = new.id


@bot.event
async def on_message_delete(msg):
    if msg.guild and not msg.author.bot and msg.content:
        e = themed_embed(msg.guild, "Message deleted", msg.content[:1500])
        e.add_field(name="Author", value=msg.author.mention)
        e.add_field(name="Channel", value=msg.channel.mention)
        await send_ch(msg.guild, "modlog", embed=e)


@bot.event
async def on_message_edit(before, after):
    if after.guild and not after.author.bot and before.content != after.content:
        e = themed_embed(after.guild, "Message edited")
        e.add_field(name="Before", value=before.content[:900] or "—", inline=False)
        e.add_field(name="After", value=after.content[:900] or "—", inline=False)
        e.add_field(name="Author", value=after.author.mention)
        e.add_field(name="Jump", value=f"[link]({after.jump_url})")
        await send_ch(after.guild, "modlog", embed=e)


# ───────────────────────── welcome / leave / logs ─────────────────────────
@bot.event
async def on_member_join(m):
    await send_ch(m.guild, "welcome", content=T(m.guild, "welcome", user=m.mention, name=m.display_name,
                                                server=m.guild.name, count=m.guild.member_count))
    e = themed_embed(m.guild, "Member joined", f"{m.mention} (`{m.id}`)")
    e.add_field(name="Account created", value=discord.utils.format_dt(m.created_at, "R"))
    e.set_thumbnail(url=m.display_avatar.url)
    await send_ch(m.guild, "logs", embed=e)


@bot.event
async def on_member_remove(m):
    await send_ch(m.guild, "leave", content=T(m.guild, "leave", name=m.display_name,
                                              server=m.guild.name, count=m.guild.member_count))
    e = themed_embed(m.guild, "Member left", f"{m} (`{m.id}`)")
    e.set_thumbnail(url=m.display_avatar.url)
    await send_ch(m.guild, "logs", embed=e)


CH_KINDS = Literal["welcome", "leave", "logs", "modlog", "xp", "vchelp", "ticketlog"]
THEMES = Literal["classic", "noir", "pirate", "cyber", "royal"]


@bot.hybrid_command(description="Set a channel: welcome, leave, logs, modlog, xp, vchelp, ticketlog")
@commands.has_permissions(manage_guild=True)
async def setchannel(ctx, kind: CH_KINDS, channel: discord.TextChannel):
    db.g(ctx.guild.id)["ch"][kind] = channel.id
    await done(ctx, f"✅ `{kind}` → {channel.mention}")


@bot.hybrid_command(description="Disable a channel feature")
@commands.has_permissions(manage_guild=True)
async def clearchannel(ctx, kind: CH_KINDS):
    db.g(ctx.guild.id)["ch"].pop(kind, None)
    await done(ctx, f"✅ `{kind}` disabled.")


@bot.hybrid_command(description="Show configured channels")
@commands.has_permissions(manage_guild=True)
async def channels(ctx):
    g = db.g(ctx.guild.id)
    await done(ctx, "\n".join(f"**{k}**: <#{v}>" for k, v in g["ch"].items()) or "Nothing set.")


@bot.hybrid_command(description="Turn bot DMs for punishments on/off (default off)")
@commands.has_permissions(manage_guild=True)
async def botdm(ctx, state: Literal["on", "off"]):
    db.g(ctx.guild.id)["dm"] = state == "on"
    await done(ctx, f"✅ Bot DMs **{state}**.")


@bot.hybrid_command(description="Role pinged for VC help requests")
@commands.has_permissions(manage_guild=True)
async def modrole(ctx, role: discord.Role):
    db.g(ctx.guild.id)["modrole"] = role.id
    await done(ctx, f"✅ Mod role: {role.mention}")


# ───────────────────────── themes & custom messages ─────────────────────────
@bot.hybrid_command(description="Change the bot's voice: classic, noir, pirate, cyber, royal")
@commands.has_permissions(manage_guild=True)
async def theme(ctx, name: THEMES):
    db.g(ctx.guild.id)["theme"] = name
    await ctx.send(embed=themed_embed(ctx.guild, f"Theme: {name}", T(ctx.guild, "welcome", user=ctx.author.mention,
                                                                      name=ctx.author.display_name,
                                                                      server=ctx.guild.name,
                                                                      count=ctx.guild.member_count)))


@bot.hybrid_command(description="Override one bot message. See /msgkeys for names")
@commands.has_permissions(manage_guild=True)
async def msgset(ctx, key: str, *, text: str):
    if key not in msgs.KEYS:
        return await done(ctx, "❌ Unknown key. Use `/msgkeys`.")
    db.g(ctx.guild.id)["custom_msgs"][key] = text
    await done(ctx, f"✅ `{key}` updated. Preview:\n" + T(ctx.guild, key, user=ctx.author.mention,
                                                           name=ctx.author.display_name, server=ctx.guild.name,
                                                           count=1, reason="test", n=1, duration="10m",
                                                           channel=ctx.channel.mention, level=5, title="Test",
                                                           nick="Nick", secs=5, param="x", usage=".x", since="now"))


@bot.hybrid_command(description="Reset a custom message (or 'all')")
@commands.has_permissions(manage_guild=True)
async def msgreset(ctx, key: str):
    cm = db.g(ctx.guild.id)["custom_msgs"]
    cm.clear() if key == "all" else cm.pop(key, None)
    await done(ctx, "✅ Reset.")


@bot.hybrid_command(description="List message keys and their placeholders")
@commands.has_permissions(manage_guild=True)
async def msgkeys(ctx):
    await done(ctx, "\n".join(f"`{k}` {{{v.replace(' ', '}} {{')}}}" if v else f"`{k}`"
                              for k, v in msgs.KEYS.items())[:1900])


@bot.hybrid_command(aliases=["welcomemsg"], description="Set the welcome message ({user} {name} {server} {count})")
@commands.has_permissions(manage_guild=True)
async def setwelcome(ctx, *, text: str):
    db.g(ctx.guild.id)["custom_msgs"]["welcome"] = text
    await done(ctx, T(ctx.guild, "ok"))


@bot.hybrid_command(aliases=["leavemsg"], description="Set the leave message ({name} {server} {count})")
@commands.has_permissions(manage_guild=True)
async def setleave(ctx, *, text: str):
    db.g(ctx.guild.id)["custom_msgs"]["leave"] = text
    await done(ctx, T(ctx.guild, "ok"))


@bot.hybrid_command(description="Preview the welcome message")
@commands.has_permissions(manage_guild=True)
async def welcometest(ctx):
    await done(ctx, T(ctx.guild, "welcome", user=ctx.author.mention, name=ctx.author.display_name,
                      server=ctx.guild.name, count=ctx.guild.member_count))


# ───────────────────────── moderation ─────────────────────────
@bot.hybrid_command(description="Kick a member")
@commands.has_permissions(kick_members=True)
async def kick(ctx, member: discord.Member, *, reason: str = "No reason provided"):
    if not can_act(ctx, member):
        return await done(ctx, T(ctx.guild, "cant_act"))
    await try_dm(ctx.guild, member, f"You were kicked from **{ctx.guild.name}**: {reason}")
    await member.kick(reason=f"{ctx.author}: {reason}")
    await done(ctx, T(ctx.guild, "kick", user=member, reason=reason))
    await case(ctx.guild, "Kick", ctx.author, member, reason)


@bot.hybrid_command(description="Ban a user (works by ID too)")
@commands.has_permissions(ban_members=True)
async def ban(ctx, user: discord.User, *, reason: str = "No reason provided"):
    member = ctx.guild.get_member(user.id)
    if member and not can_act(ctx, member):
        return await done(ctx, T(ctx.guild, "cant_act"))
    if member:
        await try_dm(ctx.guild, member, f"You were banned from **{ctx.guild.name}**: {reason}")
    await ctx.guild.ban(user, reason=f"{ctx.author}: {reason}", delete_message_days=0)
    await done(ctx, T(ctx.guild, "ban", user=user, reason=reason))
    await case(ctx.guild, "Ban", ctx.author, user, reason, 0xE74C3C)


@bot.hybrid_command(description="Unban a user by ID")
@commands.has_permissions(ban_members=True)
async def unban(ctx, user: discord.User, *, reason: str = "No reason provided"):
    await ctx.guild.unban(user, reason=f"{ctx.author}: {reason}")
    await done(ctx, T(ctx.guild, "unban", user=user))
    await case(ctx.guild, "Unban", ctx.author, user, reason, 0x2ECC71)


@bot.hybrid_command(description="Warn a member")
@commands.has_permissions(moderate_members=True)
async def warn(ctx, member: discord.Member, *, reason: str = "No reason provided"):
    if not can_act(ctx, member):
        return await done(ctx, T(ctx.guild, "cant_act"))
    w = db.g(ctx.guild.id)["warns"].setdefault(str(member.id), [])
    w.append({"mod": ctx.author.id, "reason": reason, "t": int(time.time())})
    await try_dm(ctx.guild, member, f"You were warned in **{ctx.guild.name}**: {reason}")
    await done(ctx, T(ctx.guild, "warn", user=member, n=len(w), reason=reason))
    await case(ctx.guild, f"Warn #{len(w)}", ctx.author, member, reason, 0xF1C40F)


@bot.hybrid_command(aliases=["warns"], description="View warnings")
@commands.has_permissions(moderate_members=True)
async def warnings(ctx, member: discord.Member):
    w = db.g(ctx.guild.id)["warns"].get(str(member.id), [])
    if not w:
        return await done(ctx, T(ctx.guild, "nowarns"))
    lines = [f"`{i+1}.` {x['reason']} — <@{x['mod']}> <t:{x['t']}:R>" for i, x in enumerate(w[-10:])]
    await done(ctx, f"**Warnings for {member}**\n" + "\n".join(lines))


@bot.hybrid_command(description="Clear all warnings of a member")
@commands.has_permissions(moderate_members=True)
async def clearwarns(ctx, member: discord.Member):
    db.g(ctx.guild.id)["warns"].pop(str(member.id), None)
    await done(ctx, T(ctx.guild, "clearwarns", user=member))
    await case(ctx.guild, "Warnings cleared", ctx.author, member, color=0x2ECC71)


@bot.hybrid_command(aliases=["timeout"], description="Mute a member. Duration e.g. 10m 2h 1d")
@commands.has_permissions(moderate_members=True)
async def mute(ctx, member: discord.Member, duration: str = "10m", *, reason: str = "No reason provided"):
    d = parse_dur(duration)
    if not d:
        return await done(ctx, T(ctx.guild, "bad_duration"))
    if not can_act(ctx, member):
        return await done(ctx, T(ctx.guild, "cant_act"
              
await member.timeout(d, reason=f"{ctx.author}: {reason}")
    await try_dm(ctx.guild, member, f"You were muted in **{ctx.guild.name}** for {duration}: {reason}")
    await done(ctx, T(ctx.guild, "mute", user=member, duration=duration))
    await case(ctx.guild, f"Mute ({duration})", ctx.author, member, reason)


@bot.hybrid_command(aliases=["untimeout"], description="Unmute a member")
@commands.has_permissions(moderate_members=True)
async def unmute(ctx, member: discord.Member):
    await member.timeout(None)
    await done(ctx, T(ctx.guild, "unmute", user=member))
    await case(ctx.guild, "Unmute", ctx.author, member, color=0x2ECC71)


@bot.hybrid_command(description="Show one moderation case")
@commands.has_permissions(moderate_members=True)
async def case_info(ctx, number: int):
    cs = db.g(ctx.guild.id)["cases"]
    if not 1 <= number <= len(cs):
        return await done(ctx, "❌ No such case.")
    c = cs[number - 1]
    e = themed_embed(ctx.guild, f"Case #{c['id']} • {c['a']}")
    e.add_field(name="User", value=f"<@{c['u']}>")
    e.add_field(name="Moderator", value=f"<@{c['mod']}>" if c["mod"] else "Automod")
    e.add_field(name="When", value=f"<t:{c['t']}:R>")
    e.add_field(name="Reason", value=c["r"] or "—", inline=False)
    await ctx.send(embed=e, ephemeral=True)


@bot.hybrid_command(description="Moderation history of a member")
@commands.has_permissions(moderate_members=True)
async def history(ctx, member: discord.User):
    cs = [c for c in db.g(ctx.guild.id)["cases"] if c["u"] == member.id][-10:]
    if not cs:
        return await done(ctx, T(ctx.guild, "nowarns"))
    lines = [f"`#{c['id']}` **{c['a']}** — {c['r'] or '—'} (<t:{c['t']}:R>)" for c in cs]
    await ctx.send(embed=themed_embed(ctx.guild, f"History: {member}", "\n".join(lines)), ephemeral=True)


@bot.hybrid_command(aliases=["clear"], description="Delete messages (optionally from one member)")
@commands.has_permissions(manage_messages=True)
async def purge(ctx, amount: commands.Range[int, 1, 500], member: Optional[discord.Member] = None):
    await ctx.defer(ephemeral=True)
    if ctx.interaction is None:
        try:
            await ctx.message.delete()
        except discord.HTTPException:
            pass
    check = (lambda m: m.author == member) if member else (lambda m: True)
    deleted = await ctx.channel.purge(limit=amount, check=check)
    await done(ctx, T(ctx.guild, "purge", n=len(deleted)))
    await case(ctx.guild, "Purge", ctx.author, ctx.author, f"{len(deleted)} msgs in {ctx.channel.mention}", 0x95A5A6)


@bot.hybrid_command(description="Lock a channel")
@commands.has_permissions(manage_channels=True)
async def lock(ctx, channel: Optional[discord.TextChannel] = None, *, reason: str = "No reason provided"):
    ch = channel or ctx.channel
    ow = ch.overwrites_for(ctx.guild.default_role)
    ow.send_messages = False
    await ch.set_permissions(ctx.guild.default_role, overwrite=ow, reason=f"{ctx.author}: {reason}")
    await done(ctx, T(ctx.guild, "lock", channel=ch.mention))
    await case(ctx.guild, "Channel locked", ctx.author, ctx.author, f"{ch.mention} — {reason}", 0x95A5A6)


@bot.hybrid_command(description="Unlock a channel")
@commands.has_permissions(manage_channels=True)
async def unlock(ctx, channel: Optional[discord.TextChannel] = None):
    ch = channel or ctx.channel
    ow = ch.overwrites_for(ctx.guild.default_role)
    ow.send_messages = None
    await ch.set_permissions(ctx.guild.default_role, overwrite=ow)
    await done(ctx, T(ctx.guild, "unlock", channel=ch.mention))
    await case(ctx.guild, "Channel unlocked", ctx.author, ctx.author, ch.mention, 0x2ECC71)


@bot.hybrid_command(aliases=["nickname"], description="Change (or reset) a member's nickname")
@commands.has_permissions(manage_nicknames=True)
async def nick(ctx, member: discord.Member, *, nickname: Optional[str] = None):
    if member != ctx.author and not can_act(ctx, member):
        return await done(ctx, T(ctx.guild, "cant_act"))
    await member.edit(nick=nickname)
    key = "nick_set" if nickname else "nick_reset"
    await done(ctx, T(ctx.guild, key, user=member, nick=nickname))


@bot.hybrid_command(description="Set yourself AFK")
async def afk(ctx, *, reason: str = "AFK"):
    db.g(ctx.guild.id)["afk"][str(ctx.author.id)] = {"r": reason[:200], "t": time.time()}
    await done(ctx, T(ctx.guild, "afk_set", reason=reason[:200]))


@bot.hybrid_command(description="Toggle automod: links, spam, mentions, badwords")
@commands.has_permissions(manage_guild=True)
async def automodset(ctx, option: Literal["links", "spam", "mentions", "badwords"], state: Literal["on", "off"]):
    db.g(ctx.guild.id)["automod"][option] = state == "on"
    await done(ctx, f"✅ Automod `{option}` **{state}**.")


@bot.hybrid_command(description="Manage bad word list")
@commands.has_permissions(manage_guild=True)
async def badword(ctx, action: Literal["add", "remove", "list"], *, word: Optional[str] = None):
    bw = db.g(ctx.guild.id)["badwords"]
    if action == "list":
        return await done(ctx, "||" + ", ".join(bw) + "||" if bw else "Empty.")
    if not word:
        return await done(ctx, T(ctx.guild, "bad_arg"))
    w = word.lower()
    if action == "add" and w not in bw:
        bw.append(w)
    elif action == "remove" and w in bw:
        bw.remove(w)
    await done(ctx, T(ctx.guild, "ok"))


# ───────────────────────── avatar / banner ─────────────────────────
def img_embed(guild, title, url):
    return themed_embed(guild, title).set_image(url=url)


@bot.hybrid_command(aliases=["av"], description="Show a user's avatar")
async def avatar(ctx, user: Optional[discord.User] = None):
    user = user or ctx.author
    await ctx.send(embed=img_embed(ctx.guild, f"{user.display_name}'s avatar", user.display_avatar.url))


@bot.hybrid_command(aliases=["sav", "gav"], description="Show a member's server avatar")
async def serveravatar(ctx, member: Optional[discord.Member] = None):
    member = member or ctx.author
    if not member.guild_avatar:
        return await done(ctx, "❌ No server avatar set.")
    await ctx.send(embed=img_embed(ctx.guild, f"{member.display_name}'s server avatar", member.guild_avatar.url))


@bot.hybrid_command(aliases=["icon"], description="Show the server icon")
async def servericon(ctx):
    if not ctx.guild.icon:
        return await done(ctx, "❌ No server icon.")
    await ctx.send(embed=img_embed(ctx.guild, ctx.guild.name, ctx.guild.icon.url))


@bot.hybrid_command(description="Show a user's profile banner")
async def banner(ctx, user: Optional[discord.User] = None):
    user = await bot.fetch_user((user or ctx.author).id)
    if not user.banner:
        return await done(ctx, "❌ That user has no banner.")
    await ctx.send(embed=img_embed(ctx.guild, f"{user.display_name}'s banner", user.banner.url))


@bot.hybrid_command(description="Show the server banner")
async def serverbanner(ctx):
    if not ctx.guild.banner:
        return await done(ctx, "❌ No server banner.")
    await ctx.send(embed=img_embed(ctx.guild, ctx.guild.name, ctx.guild.banner.url))


# ───────────────────────── say / sticky ─────────────────────────
@bot.hybrid_command(description="Make the bot say something here")
@commands.has_permissions(manage_messages=True)
async def say(ctx, *, message: str):
    if ctx.interaction:
        await ctx.interaction.response.send_message(T(ctx.guild, "say_ok"), ephemeral=True)
    else:
        try:
            await ctx.message.delete()
        except discord.HTTPException:
            pass
    await ctx.channel.send(message, allowed_mentions=NOPING)


@bot.hybrid_command(description="Make the bot say something in a channel")
@commands.has_permissions(manage_messages=True)
async def sayin(ctx, channel: discord.TextChannel, *, message: str):
    await channel.send(message, allowed_mentions=NOPING)
    await done(ctx, T(ctx.guild, "say_ok"))


@bot.hybrid_command(description="Set a sticky message in this channel")
@commands.has_permissions(manage_messages=True)
async def sticky(ctx, *, message: str):
    db.g(ctx.guild.id)["sticky"][str(ctx.channel.id)] = {"text": message, "last": None}
    await done(ctx, T(ctx.guild, "sticky_on"))


@bot.hybrid_command(description="Remove the sticky message in this channel")
@commands.has_permissions(manage_messages=True)
async def unsticky(ctx):
    s = db.g(ctx.guild.id)["sticky"].pop(str(ctx.channel.id), None)
    if s and s.get("last"):
        try:
            m = await ctx.channel.fetch_message(s["last"])
            await m.delete()
        except discord.HTTPException:
            pass
    await done(ctx, T(ctx.guild, "sticky_off"))


# ───────────────────────── xp commands ─────────────────────────
@bot.hybrid_command(description="Set the level-up channel (empty = disable level-up messages)")
@commands.has_permissions(manage_guild=True)
async def xpset(ctx, channel: Optional[discord.TextChannel] = None):
    g = db.g(ctx.guild.id)
    if channel:
        g["ch"]["xp"] = channel.id
        await done(ctx, f"✅ Level-ups will be sent in {channel.mention}.")
    else:
        g["ch"].pop("xp", None)
        await done(ctx, "✅ Level-up messages disabled (XP still counts).")


@bot.hybrid_command(description="Give a role at a level")
@commands.has_permissions(manage_roles=True)
async def xpreward(ctx, level: commands.Range[int, 1, 1000], role: discord.Role):
    db.g(ctx.guild.id)["rewards"][str(level)] = role.id
    await done(ctx, f"✅ Level {level} → {role.mention}")


@bot.hybrid_command(aliases=["level", "lvl"], description="Show your rank card")
async def rank(ctx, member: Optional[discord.Member] = None):
    member = member or ctx.author
    g = db.g(ctx.guild.id)
    u = g["xp"].get(str(member.id), {"xp": 0, "lvl": 0, "msgs": 0})
    order = sorted(g["xp"].items(), key=lambda kv: (kv[1]["lvl"], kv[1]["xp"]), reverse=True)
    pos = next((i + 1 for i, (k, _) in enumerate(order) if k == str(member.id)), "—")
    n = need(u["lvl"])
    filled = int(10 * u["xp"] / n)
    e = themed_embed(ctx.guild, member.display_name, f"*{msgs.rank_title(g['theme'], u['lvl'])}*")
    e.set_thumbnail(url=member.display_avatar.url)
    e.add_field(name="Level", value=u["lvl"])
    e.add_field(name="Rank", value=f"#{pos}")
    e.add_field(name="Messages", value=u["msgs"])
    e.add_field(name="Progress", value=f"`{'█' * filled}{'░' * (10 - filled)}` {u['xp']}/{n} XP", inline=False)
    await ctx.send(embed=e)


@bot.hybrid_command(aliases=["lb", "top"], description="XP leaderboard")
async def leaderboard(ctx):
    g = db.g(ctx.guild.id)
    order = sorted(g["xp"].items(), key=lambda kv: (kv[1]["lvl"], kv[1]["xp"]), reverse=True)[:10]
    if not order:
        return await done(ctx, "No XP yet.")
    lines = [f"`{i+1}.` <@{k}> — Lv **{v['lvl']}** *{msgs.rank_title(g['theme'], v['lvl'])}*"
             for i, (k, v) in enumerate(order)]
    await ctx.send(embed=themed_embed(ctx.guild, "🏆 Leaderboard", "\n".join(lines)), allowed_mentions=NOPING)


# ───────────────────────── tickets ─────────────────────────
class TicketPanel(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(label="Open Ticket", emoji="🎫", style=discord.ButtonStyle.green, custom_id="ticket:open")
    async def open(self, i: discord.Interaction, b):
        t = db.g(i.guild_id)["ticket"]
        cat = i.guild.get_channel(t["category"]) if t["category"] else None
        for c in (cat.text_channels if cat else i.guild.text_channels):
            if c.topic == f"ticket:{i.user.id}":
                return await i.response.send_message(T(i.guild, "ticket_exists", channel=c.mention), ephemeral=True)
        role = i.guild.get_role(t["role"]) if t["role"] else None
        ow = {
            i.guild.default_role: discord.PermissionOverwrite(view_channel=False),
            i.user: discord.PermissionOverwrite(view_channel=True, send_messages=True, attach_files=True),
            i.guild.me: discord.PermissionOverwrite(view_channel=True, send_messages=True, manage_channels=True),
        }
        if role:
            ow[role] = discord.PermissionOverwrite(view_channel=True, send_messages=True)
        t["n"] += 1
        ch = await i.guild.create_text_channel(f"ticket-{t['n']:04d}", category=cat, topic=f"ticket:{i.user.id}",
                                               overwrites=ow)
        e = themed_embed(i.guild, f"🎫 Ticket #{t['n']:04d}", T(i.guild, "ticket_welcome", user=i.user.mention))
        await ch.send(f"{i.user.mention} {role.mention if role else ''}", embed=e, view=CloseView())
        await i.response.send_message(T(i.guild, "ticket_open", channel=ch.mention), ephemeral=True)
        await send_ch(i.guild, "ticketlog", content=f"🎫 {i.user.mention} opened {ch.mention}")


class CloseView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(label="Close", emoji="🔒", style=discord.ButtonStyle.red, custom_id="ticket:close")
    async def close(self, i: discord.Interaction, b):
        t = db.g(i.guild_id)["ticket"]
        owner = i.channel.topic == f"ticket:{i.user.id}"
        staff = i.user.guild_permissions.manage_channels or (t["role"] and i.user.get_role(t["role"]))
        if not (owner or staff):
            return await i.response.send_message(T(i.guild, "ticket_denied"), ephemeral=True)
        await i.response.send_message(T(i.guild, "ticket_closing"))
        await send_ch(i.guild, "ticketlog", content=f"🔒 `#{i.channel.name}` closed by {i.user.mention}")
        await asyncio.sleep(5)
        await i.channel.delete()


@bot.hybrid_command(description="Post the ticket panel")
@commands.has_permissions(administrator=True)
async def ticketsetup(ctx, category: discord.CategoryChannel, role: discord.Role,
                      channel: Optional[discord.TextChannel] = None):
    t = db.g(ctx.guild.id)["ticket"]
    t["category"], t["role"] = category.id, role.id
    ch = channel or ctx.channel
    await ch.send(embed=themed_embed(ctx.guild, "🎫 Support", "Press the button to open a ticket."),
                  view=TicketPanel())
    await done(ctx, T(ctx.guild, "ok"))


# ───────────────────────── reaction roles ─────────────────────────
@bot.hybrid_command(aliases=["rr"], description="Add a reaction role to a message in this channel")
@commands.has_permissions(manage_roles=True)
async def reactionrole(ctx, message_id: str, emoji: str, role: discord.Role):
    if role >= ctx.guild.me.top_role:
        return await done(ctx, T(ctx.guild, "bot_perm"))
    msg = await ctx.channel.fetch_message(int(message_id))
    await msg.add_reaction(emoji)
    db.g(ctx.guild.id)["rr"].setdefault(str(msg.id), {})[emoji] = role.id
    await done(ctx, f"✅ {emoji} → {role.mention}")


@bot.hybrid_command(description="Remove a reaction role")
@commands.has_permissions(manage_roles=True)
async def rrremove(ctx, message_id: str, emoji: str):
    db.g(ctx.guild.id)["rr"].get(message_id, {}).pop(emoji, None)
    await done(ctx, T(ctx.guild, "ok"))


async def _rr(p, add):
    if not p.guild_id or p.user_id == bot.user.id:
        return
    rid = db.g(p.guild_id)["rr"].get(str(p.message_id), {}).get(str(p.emoji))
    guild = bot.get_guild(p.guild_id)
    role = guild.get_role(rid) if rid else None
    member = guild.get_member(p.user_id)
    if role and member:
        try:
            await (member.add_roles(role) if add else member.remove_roles(role))
        except discord.HTTPException:
            pass


@bot.event
async def on_raw_reaction_add(p):
    await _rr(p, True)


@bot.event
async def on_raw_reaction_remove(p):
    await _rr(p, False)


# ───────────────────────── temporary voice channels ─────────────────────────
@bot.hybrid_command(description="Create the 'Join to Create' voice channel")
@commands.has_permissions(manage_channels=True)
async def vcsetup(ctx):
    cat = await ctx.guild.create_category("Temp Voice")
    ch = await ctx.guild.create_voice_channel("➕ Join to Create", category=cat)
    db.g(ctx.guild.id)["vc"]["create"] = ch.id
    await done(ctx, f"✅ Created {ch.mention}. Join it to get your own VC.")


@bot.event
async def on_voice_state_update(member, before, after):
    g = db.g(member.guild.id)
    if after.channel and g["vc"]["create"] == after.channel.id:
        try:
            ch = await member.guild.create_voice_channel(f"{member.display_name}'s VC",
                                                         category=after.channel.category)
            g["tempvc"][str(ch.id)] = member.id
            await member.move_to(ch)
        except discord.HTTPException:
            pass
    if before.channel and str(before.channel.id) in g["tempvc"] and before.channel != after.channel:
        ch = before.channel
        humans = [m for m in ch.members if not m.bot]
        if not humans:
            g["tempvc"].pop(str(ch.id), None)
            try:
                await ch.delete()
            except discord.HTTPException:
                pass
        elif g["tempvc"][str(ch.id)] == member.id:
            g["tempvc"][str(ch.id)] = humans[0].id


class NameModal(discord.ui.Modal, title="Rename your VC"):
    name = discord.ui.TextInput(label="New name", max_length=80)

    def __init__(self, ch):
        super().__init__()
        self.ch = ch

    async def on_submit(self, i):
        await self.ch.edit(name=str(self.name))
        await i.response.send_message(T(i.guild, "ok"), ephemeral=True)


class LimitModal(discord.ui.Modal, title="User limit"):
    limit = discord.ui.TextInput(label="Limit (0 = unlimited)", max_length=2)

    def __init__(self, ch):
        super().__init__()
        self.ch = ch

    async def on_submit(self, i):
        if not str(self.limit).isdigit():
            return await i.response.send_message(T(i.guild, "bad_arg"), ephemeral=True)
        await self.ch.edit(user_limit=int(str(self.limit)))
        await i.response.send_message(T(i.guild, "ok"), ephemeral=True)


class VcView(discord.ui.View):
    def __init__(self, ch):
        super().__init__(timeout=300)
        self.ch = ch

    async def interaction_check(self, i):
        owner = db.g(i.guild_id)["tempvc"].get(str(self.ch.id))
        if i.user.id == owner or i.data.get("custom_id") == "claim":
            return True
        await i.response.send_message("❌ Only the VC owner can use this.", ephemeral=True)
        return False

    async def _perm(self, i, **kw):
        ow = self.ch.overwrites_for(i.guild.default_role)
        for k, v in kw.items():
            setattr(ow, k, v)
        await self.ch.set_permissions(i.guild.default_role, overwrite=ow)
        await i.response.send_message(T(i.guild, "ok"), ephemeral=True)

    @discord.ui.button(label="Lock", emoji="🔒")
    async def b_lock(self, i, b):
        await self._perm(i, connect=False)

    @discord.ui.button(label="Unlock", emoji="🔓")
    async def b_unlock(self, i, b):
        await self._perm(i, connect=None)

    @discord.ui.button(label="Hide", emoji="🙈")
    async def b_hide(self, i, b):
        await self._perm(i, view_channel=False)

    @discord.ui.button(label="Unhide", emoji="👁️")
    async def b_unhide(self, i, b):
        await self._perm(i, view_channel=None)

    @discord.ui.button(label="Rename", emoji="✏️")
    async def b_rename(self, i, b):
        await i.response.send_modal(NameModal(self.ch))

    @discord.ui.button(label="Limit", emoji="👥")
    async def b_limit(self, i, b):
        await i.response.send_modal(LimitModal(self.ch))

    @discord.ui.button(label="Claim", emoji="👑", custom_id="claim")
    async def b_claim(self, i, b):
        g = db.g(i.guild_id)
        owner = g["tempvc"].get(str(self.ch.id))
        if i.user not in self.ch.members:
            return await i.response.send_message("❌ Join the VC first.", ephemeral=True)
        if any(m.id == owner for m in self.ch.members):
            return await i.response.send_message("❌ The owner is still here.", ephemeral=True)
        g["tempvc"][str(self.ch.id)] 
"""
Message engine: every bot reply is picked at random from a themed pool.
Admins can switch theme (/theme) or override any single message (/msgset).
Placeholders per key are listed in KEYS.
"""
import random


class Safe(dict):
    def __missing__(self, k):
        return "{" + k + "}"


# key -> placeholders you can use in /msgset
KEYS = {
    "kick": "user reason", "ban": "user reason", "unban": "user",
    "warn": "user n reason", "clearwarns": "user", "nowarns": "",
    "mute": "user duration", "unmute": "user",
    "purge": "n", "lock": "channel", "unlock": "channel",
    "nick_set": "user nick", "nick_reset": "user",
    "afk_set": "reason", "afk_back": "user", "afk_mention": "user reason since",
    "welcome": "user name server count", "leave": "name server count",
    "levelup": "user level title",
    "no_perm": "", "missing_arg": "param usage", "cooldown": "secs",
    "bot_perm": "", "error": "", "bad_arg": "", "cant_act": "", "bad_duration": "",
    "ticket_exists": "channel", "ticket_open": "channel", "ticket_closing": "",
    "ticket_denied": "", "ticket_welcome": "user",
    "vc_not_in": "", "vc_nohelp": "", "vchelp_sent": "", "wv_jump": "channel",
    "wv_none": "", "wv_join": "channel",
    "am_links": "user", "am_spam": "user", "am_mentions": "user", "am_badwords": "user",
    "sticky_on": "", "sticky_off": "", "say_ok": "", "ok": "",
}

META = {
    "classic": dict(color=0x5865F2, footers=["Keeping things tidy.", "Server staff team", "Moderation log"]),
    "noir": dict(color=0x2C2F33, footers=["The city never sleeps.", "Case filed. Lights out.",
                                          "Another night, another file."]),
    "pirate": dict(color=0xC0392B, footers=["Logged in the captain's ledger.", "Yo ho ho!", "Fair winds, crew."]),
    "cyber": dict(color=0x00FFC8, footers=["// log.commit()", "[ SYSTEM OK ]", "node: moderation::core"]),
    "royal": dict(color=0xD4AF37, footers=["By decree of the court.", "Recorded in the royal archives.",
                                           "Long live the realm."]),
}

RANKS = {
    "classic": [(0, "Newcomer"), (5, "Regular"), (10, "Active"), (20, "Veteran"), (35, "Elite"), (50, "Legend")],
    "noir": [(0, "Stray"), (5, "Informant"), (10, "Street Witness"), (20, "Detective"), (35, "Chief"), (50, "Kingpin")],
    "pirate": [(0, "Stowaway"), (5, "Deckhand"), (10, "Sailor"), (20, "First Mate"), (35, "Captain"), (50, "Pirate King")],
    "cyber": [(0, "Script Kiddie"), (5, "Netrunner"), (10, "Hacker"), (20, "Architect"), (35, "Overlord"), (50, "Singularity")],
    "royal": [(0, "Peasant"), (5, "Squire"), (10, "Knight"), (20, "Baron"), (35, "Duke"), (50, "Sovereign")],
}


def rank_title(theme, lvl):
    title = RANKS.get(theme, RANKS["classic"])[0][1]
    for need, name in RANKS.get(theme, RANKS["classic"]):
        if lvl >= need:
            title = name
    return title


def footer(theme):
    return random.choice(META.get(theme, META["classic"])["footers"])


def color(theme):
    return META.get(theme, META["classic"])["color"]


M = {}

M["classic"] = {
    "kick": ["👢 **{user}** has been kicked. Reason: {reason}",
             "👢 Out the door: **{user}**. ({reason})",
             "👢 **{user}** was shown the exit. Reason: {reason}"],
    "ban": ["🔨 **{user}** has been banned. Reason: {reason}",
            "🔨 The ban hammer fell on **{user}**. ({reason})",
            "🔨 **{user}** is no longer welcome here. Reason: {reason}"],
    "unban": ["✅ **{user}** has been unbanned.", "✅ A second chance for **{user}**."],
    "warn": ["⚠️ **{user}** warned (#{n}). Reason: {reason}",
             "⚠️ Strike {n} for **{user}**: {reason}",
             "⚠️ Heads up, **{user}** — warning #{n}. {reason}"],
    "clearwarns": ["🧼 Clean slate for **{user}**.", "🧼 All warnings wiped for **{user}**."],
    "nowarns": ["✅ No warnings on record.", "✅ Squeaky clean."],
    "mute": ["🔇 **{user}** muted for {duration}.", "🔇 Silence for **{user}** — {duration}.",
             "🔇 **{user}** is on a {duration} timeout."],
    "unmute": ["🔊 **{user}** can speak again.", "🔊 **{user}** is unmuted."],
    "purge": ["🧹 Swept away **{n}** messages.", "🧹 **{n}** messages gone.", "🧹 Cleaned up {n} messages."],
    "lock": ["🔒 {channel} is locked.", "🔒 {channel} — closed for now."],
    "unlock": ["🔓 {channel} is open again.", "🔓 {channel} unlocked."],
    "nick_set": ["✏️ **{user}** is now known as **{nick}**.", "✏️ Nickname updated: **{nick}**."],
    "nick_reset": ["✏️ **{user}**'s nickname was reset.", "✏️ Nickname cleared for **{user}**."],
    "afk_set": ["💤 You're AFK: {reason}", "💤 Got it, marking you AFK — {reason}"],
    "afk_back": ["👋 Welcome back {user}! AFK removed.", "👋 {user} is back."],
    "afk_mention": ["💤 **{user}** is AFK: {reason} ({since})", "💤 **{user}** stepped away — {reason} ({since})"],
    "welcome": ["Welcome {user} to **{server}**! You are member #{count}.",
                "Hey {user}, glad you made it to **{server}**! (#{count})",
                "A new face! Say hi to {user} — member #{count} of **{server}**."],
    "leave": ["**{name}** has left **{server}**.", "**{name}** left. We're now {count} members."],
    "levelup": ["🎉 {user} reached **level {level}** — *{title}*!", "📈 {user} levelled up to **{level}** ({title})."],
    "no_perm": ["❌ You don't have permission for that.", "❌ Staff only, sorry."],
    "missing_arg": ["❌ Missing `{param}`. Usage: `{usage}`"],
    "cooldown": ["⏳ Try again in {secs}s."],
    "bot_perm": ["❌ I'm missing permissions to do that."],
    "error": ["❌ Something went wrong."],
    "bad_arg": ["❌ Invalid argument."],
    "cant_act": ["❌ I can't act on that member."],
    "bad_duration": ["❌ Use a duration like `30s`, `10m`, `2h`, `1d`, `1w`."],
    "ticket_exists": ["You already have {channel}."],
    "ticket_open": ["✅ Created {channel}."],
    "ticket_closing": ["🔒 Closing in 5 seconds…"],
    "ticket_denied": ["❌ Not allowed."],
    "ticket_welcome": ["{user}, support will be with you shortly. Describe your issue below."],
    "vc_not_in": ["❌ Join your temporary voice channel first."],
    "vc_nohelp": ["❌ No help channel set. Admins: `/setchannel vchelp #channel`."],
    "vchelp_sent": ["✅ Mods have been notified."],
    "wv_jump": ["✅ Jumped to {channel}."],
    "wv_none": ["❌ No VC help requests."],
    "wv_join": ["ℹ️ Join any voice channel then run again, or open {channel}."],
    "am_links": ["{user} ⚠️ Links aren't allowed here."],
    "am_spam": ["{user} ⚠️ Slow down — that's spam."],
    "am_mentions": ["{user} ⚠️ Too many mentions."],
    "am_badwords": ["{user} ⚠️ Watch your language."],
    "sticky_on": ["📌 Sticky set. It will repost after new messages."],
    "sticky_off": ["✅ Sticky removed."],
    "say_ok": ["✅ Sent."],
    "ok": ["✅ Done."],
}

M["noir"] = {
    "kick": ["👢 **{user}** got tossed into the rain. Reason: {reason}",
             "👢 The door swung shut behind **{user}**. {reason}"],
    "ban": ["🔨 **{user}** won't be seen in this town again. Reason: {reason}",
            "🔨 Case closed. **{user}** is gone for good. ({reason})"],
    "unban": ["✅ **{user}** walks back in from the cold."],
    "warn": ["⚠️ A quiet word for **{user}** — mark #{n}. {reason}",
             "⚠️ **{user}** is on thin ice. File #{n}: {reason}"],
    "mute": ["🔇 **{user}** keeps quiet for {duration}. Smart move.",
             "🔇 **{user}** went silent for {duration}. Nobody saw a thing."],
    "unmute": ["🔊 **{user}** finally talks."],
    "purge": ["🧹 **{n}** messages burned. No evidence left.", "🧹 I cleaned the scene. {n} messages, gone."],
    "lock": ["🔒 {channel} is sealed. Nobody in, nobody out."],
    "unlock": ["🔓 {channel} reopened. Business as usual."],
    "afk_set": ["💤 Gone dark: {reason}"],
    "afk_back": ["👋 {user} slips back out of the shadows."],
    "afk_mention": ["💤 **{user}** vanished — {reason} ({since})"],
    "welcome": ["A stranger walks into **{server}**: {user}. Member #{count}.",
                "The door creaks open. {user} steps into **{server}**. (#{count})"],
    "leave": ["**{name}** left **{server}** without a word."],
    "levelup": ["📈 {user} climbed to level **{level}**. They call them *{title}* now."],
    "no_perm": ["❌ You don't have the badge for that."],
    "ticket_open": ["✅ File opened: {channel}."],
    "ticket_welcome": ["{user}, take a seat. Tell us what happened."],
    "vchelp_sent": ["✅ The mods got your tip."],
    "wv_jump": ["✅ You've arrived at {channel}."],
}

M["pirate"] = {
    "kick": ["👢 **{user}** walked the plank! ({reason})", "👢 Overboard with **{user}**! {reason}"],
    "ban": ["🔨 **{user}** be banished from the seven seas! ({reason})",
            "🔨 **{user}** be marooned forever! {reason}"],
    "unban": ["✅ **{user}** be welcome aboard again."],
    "warn": ["⚠️ Arr, **{user}**, that be strike #{n}! {reason}",
             "⚠️ A warnin' shot across **{user}**'s bow (#{n}): {reason}"],
    "mute": ["🔇 **{user}** be gagged for {duration}!", "🔇 Hush, **{user}**! {duration} in the brig."],
    "unmute": ["🔊 **{user}** be free of the brig!"],
    "purge": ["🧹 Swabbed **{n}** messages off the deck!"],
    "lock": ["🔒 {channel} be locked tight, matey!"],
    "unlock": ["🔓 {channel} be open to all hands!"],
    "afk_set": ["💤 Off to the crow's nest: {reason}"],
    "afk_back": ["👋 {user} be back on deck!"],
    "afk_mention": ["💤 **{user}** be away, savvy? {reason} ({since})"],
    "welcome": ["Ahoy {user}! Welcome aboard **{server}**, crew member #{count}!",
                "Yo ho ho! {user} joins the crew of **{server}** (#{count})!"],
    "leave": ["**{name}** jumped ship from **{server}**."],
    "levelup": ["🏴‍☠️ {user} be level **{level}** now — *{title}*!"],
    "no_perm": ["❌ Only the captain can do that, landlubber!"],
    "ticket_open": ["✅ Yer message in a bottle: {channel}."],
    "ticket_welcome": ["Ahoy {user}! The crew will tend to ye shortly."],
    "vchelp_sent": ["✅ I fired the signal flare. Mods be comin'!"],
    "wv_jump": ["✅ Set sail for {channel}!"],
}

M["cyber"] = {
    "kick": ["👢 `{user}` disconnected. // {reason}", "👢 Session terminated: `{user}` ({reason})"],
    "ban": ["🔨 `{user}` blacklisted. // {reason}", "🔨 Access revoked permanently: `{user}` ({reason})"],
    "unban": ["✅ `{user}` restored to whitelist."],
    "warn": ["⚠️ `{user}` flagged. count={n} // {reason}", "⚠️ WARN[{n}] → `{user}`: {reason}"],
    "mute": ["🔇 `{user}` muted. ttl={duration}", "🔇 Output stream of `{user}` blocked for {duration}."],
    "unmute": ["🔊 `{user}` stream restored."],
    "purge": ["🧹 Garbage collected: **{n}** messages."],
    "lock": ["🔒 {channel} → read-only mode."],
    "unlock": ["🔓 {channel} → write access restored."],
    "afk_set": ["💤 status=idle // {reason}"],
    "afk_back": ["👋 {user} is back online."],
    "afk_mention": ["💤 `{user}` idle: {reason} ({since})"],
    "welcome": ["> new connection: {user}\n> host: **{server}** | node #{count}"],
    "leave": ["> `{name}` disconnected from **{server}**."],
    "levelup": ["⚡ {user} → **LVL {level}** [{title}]"],
    "no_perm": ["❌ ACCESS DENIED."],
    "ticket_open": ["✅ Channel allocated: {channel}."],
    "ticket_welcome": ["{user} // support thread initialised. Describe the issue."],
    "vchelp_sent": ["✅ Ping sent to mod nodes."],
    "wv_jump": ["✅ Teleported to {channel}."],
}

M["royal"] = {
    "kick": ["👢 By royal decree, **{user}** is escorted from the court. ({reason})"],
    "ban": ["🔨 **{user}** is banished from the realm! ({reason})",
            "🔨 The crown has spoken: **{user}** is exiled. {reason}"],
    "unban": ["✅ The crown pardons **{user}**."],
    "warn": ["⚠️ A royal reprimand for **{user}** (#{n}): {reason}"],
    "mute": ["🔇 **{user}** is commanded to silence for {duration}."],
    "unmute": ["🔊 **{user}** may speak before the court once more."],
    "purge": ["🧹 The servants cleared **{n}** scrolls."],
    "lock": ["🔒 The gates of {channel} are shut."],
    "unlock": ["🔓 The gates of {channel} are opened."],
    "afk_set": ["💤 You are excused from court: {reason}"],
    "afk_back": ["👋 {user} returns to the court."],
    "afk_mention": ["💤 **{user}** is away from court — {reason} ({since})"],
    "welcome": ["Hear ye! {user} joins **{server}** as citizen #{count}."],
    "leave": ["**{name}** has departed the realm of **{server}**."],
    "levelup": ["👑 {user} has been raised to level **{level}** — *{title}*!"],
    "no_perm": ["❌ Thou hast no authority for this."],
    "ticket_open": ["✅ An audience is granted: {channel}."],
    "ticket_welcome": ["Welcome {user}. The court's advisors will attend you."],
    "vchelp_sent": ["✅ The guards have been summoned."],
    "wv_jump": ["✅ You have arrived in {channel}."],
}


def pick(theme, key):
    pool = M.get(theme, {}).get(key) or M["classic"].get(key) or ["…"]
    return random.choice(pool)
    if __name__ == "__main__":
    try:
        bot.run(TOKEN)
    finally:
        db.save()
    
