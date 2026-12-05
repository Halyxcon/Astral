
"""
All-in-one Discord bot  (discord.py 2.3+)
Prefixes: "/" (slash) and "." (prefix) -- every command works with both.

Setup:
  pip install -U discord.py
  set env var DISCORD_TOKEN=your_token   (or paste it in TOKEN below)
  Enable "Server Members" + "Message Content" intents in the Developer Portal.
  python bot.py
"""
import os, re, json, time, random, asyncio, traceback, datetime as dt
from collections import defaultdict, deque
from typing import Literal, Optional

import discord
from discord.ext import commands, tasks

TOKEN = os.getenv("DISCORD_TOKEN", "PASTE_TOKEN_HERE")
DATA_FILE = "data.json"

# ───────────────────────── storage ─────────────────────────
DEFAULT = dict(
    ch={},  # welcome, leave, logs, modlog, xp, vchelp, ticketlog
    welcome_msg="Welcome {user} to **{server}**! You are member #{count}.",
    leave_msg="**{name}** has left **{server}**.",
    dm=False,  # bot DMs for punishments (OFF by default)
    modrole=None,
    automod=dict(links=False, spam=False, mentions=False, badwords=False),
    badwords=[],
    ticket=dict(category=None, role=None, n=0),
    vc=dict(create=None),
    sticky={}, rr={}, xp={}, rewards={}, warns={}, afk={}, tempvc={}, vcreq=[],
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


# ───────────────────────── helpers ─────────────────────────
async def done(ctx, text, **kw):
    """Quiet reply: ephemeral for slash, auto-deleting for prefix."""
    if ctx.interaction:
        return await ctx.send(text, ephemeral=True, **kw)
    return await ctx.send(text, delete_after=8, **kw)


async def send_ch(guild, key, **kw):
    cid = db.g(guild.id)["ch"].get(key)
    ch = guild.get_channel(int(cid)) if cid else None
    if ch:
        try:
            return await ch.send(**kw)
        except discord.HTTPException:
            pass


async def modlog(guild, action, mod, target, reason=None, color=0xE67E22):
    e = discord.Embed(title=action, color=color, timestamp=discord.utils.utcnow())
    e.add_field(name="User", value=f"{target} (`{target.id}`)")
    if mod:
        e.add_field(name="Moderator", value=mod.mention)
    if reason:
        e.add_field(name="Reason", value=str(reason)[:1000], inline=False)
    await send_ch(guild, "modlog", embed=e)


async def try_dm(guild, user, text):
    if not db.g(guild.id)["dm"]:
        return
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


def fmt(text, member):
    return (text.replace("{user}", member.mention).replace("{name}", member.display_name)
            .replace("{server}", member.guild.name).replace("{count}", str(member.guild.member_count)))


@bot.check
async def guild_only(ctx):
    return ctx.guild is not None


# ───────────────────────── events ─────────────────────────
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
    await bot.change_presence(activity=discord.Activity(type=discord.ActivityType.watching, name=".help | /help"))
    print(f"Logged in as {bot} ({bot.user.id})")


@bot.event
async def on_command_error(ctx, err):
    err = getattr(err, "original", err)
    if isinstance(err, commands.CommandNotFound):
        return
    if isinstance(err, commands.MissingPermissions):
        msg = "❌ You don't have permission for that."
    elif isinstance(err, commands.MissingRequiredArgument):
        msg = f"❌ Missing `{err.param.name}`. Usage: `.{ctx.command.qualified_name} {ctx.command.signature}`"
    elif isinstance(err, commands.CommandOnCooldown):
        msg = f"⏳ Try again in {err.retry_after:.0f}s."
    elif isinstance(err, (commands.BadArgument, commands.BadLiteralArgument, commands.BadUnionArgument)):
        msg = "❌ Invalid argument."
    elif isinstance(err, commands.CheckFailure):
        return
    elif isinstance(err, discord.Forbidden):
        msg = "❌ I'm missing permissions to do that."
    else:
        traceback.print_exception(type(err), err, err.__traceback__)
        msg = "❌ Something went wrong."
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
    reason = None
    low = msg.content.lower()
    if a["links"] and LINK_RE.search(msg.content):
        reason = "Links not allowed"
    elif a["badwords"] and any(re.search(rf"\b{re.escape(w)}\b", low) for w in g["badwords"]):
        reason = "Blacklisted word"
    elif a["mentions"] and len(msg.mentions) + len(msg.role_mentions) >= 5:
        reason = "Mass mentions"
    elif a["spam"]:
        dq = spam_log[(msg.guild.id, msg.author.id)]
        now = time.time()
        dq.append(now)
        if len(dq) >= 5 and now - dq[0] < 5:
            dq.clear()
            reason = "Spam"
            try:
                await msg.author.timeout(dt.timedelta(minutes=5), reason="Automod: spam")
            except discord.HTTPException:
                pass
    if not reason:
        return False
    try:
        await msg.delete()
    except discord.HTTPException:
        pass
    await msg.channel.send(f"{msg.author.mention} ⚠️ {reason}.", delete_after=5)
    await modlog(msg.guild, f"Automod: {reason}", None, msg.author, msg.content[:500], 0xE74C3C)
    return True


# ───────────────────────── xp ─────────────────────────
xp_cd = {}


def need(lvl):  # tough curve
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
    await send_ch(msg.guild, "xp", content=f"🎉 {msg.author.mention} reached **level {u['lvl']}**!")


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

    # AFK return / mentions
    uid = str(msg.author.id)
    if uid in g["afk"] and not is_afk_cmd:
        g["afk"].pop(uid)
        await msg.channel.send(f"👋 Welcome back {msg.author.mention}, AFK removed.", delete_after=5)
    for m in msg.mentions:
        a = g["afk"].get(str(m.id))
        if a and m != msg.author:
            await msg.channel.send(f"💤 **{m.display_name}** is AFK: {a['r']} (<t:{int(a['t'])}:R>)", delete_after=8,
                                   allowed_mentions=discord.AllowedMentions.none())

    await give_xp(msg)
    await bot.process_commands(msg)

    # sticky message
    s = g["sticky"].get(str(msg.channel.id))
    if s:
        await asyncio.sleep(1)
        try:
            if s.get("last"):
                old = await msg.channel.fetch_message(s["last"])
                await old.delete()
        except discord.HTTPException:
            pass
        new = await msg.channel.send(f"📌 {s['text']}", allowed_mentions=discord.AllowedMentions.none())
        s["last"] = new.id


@bot.event
async def on_message_delete(msg):
    if msg.guild and not msg.author.bot and msg.content:
        e = discord.Embed(title="Message deleted", description=msg.content[:1500], color=0xE74C3C,
                          timestamp=discord.utils.utcnow())
        e.add_field(name="Author", value=f"{msg.author.mention}")
        e.add_field(name="Channel", value=msg.channel.mention)
        await send_ch(msg.guild, "modlog", embed=e)


@bot.event
async def on_message_edit(before, after):
    if after.guild and not after.author.bot and before.content != after.content:
        e = discord.Embed(title="Message edited", color=0xF1C40F, timestamp=discord.utils.utcnow())
        e.add_field(name="Before", value=before.content[:900] or "—", inline=False)
        e.add_field(name="After", value=after.content[:900] or "—", inline=False)
        e.add_field(name="Author", value=after.author.mention)
        e.add_field(name="Jump", value=f"[link]({after.jump_url})")
        await send_ch(after.guild, "modlog", embed=e)


# ───────────────────────── welcome / leave / join logs ─────────────────────────
@bot.event
async def on_member_join(m):
    g = db.g(m.guild.id)
    await send_ch(m.guild, "welcome", content=fmt(g["welcome_msg"], m))
    e = discord.Embed(title="Member joined", description=f"{m.mention} (`{m.id}`)", color=0x2ECC71,
                      timestamp=discord.utils.utcnow())
    e.add_field(name="Account created", value=discord.utils.format_dt(m.created_at, "R"))
    e.set_thumbnail(url=m.display_avatar.url)
    await send_ch(m.guild, "logs", embed=e)


@bot.event
async def on_member_remove(m):
    g = db.g(m.guild.id)
    await send_ch(m.guild, "leave", content=fmt(g["leave_msg"], m))
    e = discord.Embed(title="Member left", description=f"{m} (`{m.id}`)", color=0xE74C3C,
                      timestamp=discord.utils.utcnow())
    e.set_thumbnail(url=m.display_avatar.url)
    await send_ch(m.guild, "logs", embed=e)


CH_KINDS = Literal["welcome", "leave", "logs", "modlog", "xp", "vchelp", "ticketlog"]


@bot.hybrid_command(description="Set a channel: welcome, leave, logs (join/leave), modlog, xp, vchelp, ticketlog")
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
    lines = [f"**{k}**: <#{v}>" for k, v in g["ch"].items()] or ["Nothing set."]
    await done(ctx, "\n".join(lines))


@bot.hybrid_command(description="Set welcome message. Vars: {user} {name} {server} {count}")
@commands.has_permissions(manage_guild=True)
async def welcomemsg(ctx, *, text: str):
    db.g(ctx.guild.id)["welcome_msg"] = text
    await done(ctx, "✅ Welcome message updated.")


@bot.hybrid_command(description="Set leave message. Vars: {name} {server} {count}")
@commands.has_permissions(manage_guild=True)
async def leavemsg(ctx, *, text: str):
    db.g(ctx.guild.id)["leave_msg"] = text
    await done(ctx, "✅ Leave message updated.")


@bot.hybrid_command(description="Preview the welcome message")
@commands.has_permissions(manage_guild=True)
async def welcometest(ctx):
    await done(ctx, fmt(db.g(ctx.guild.id)["welcome_msg"], ctx.author))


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


# ───────────────────────── moderation ─────────────────────────
@bot.hybrid_command(description="Kick a member")
@commands.has_permissions(kick_members=True)
async def kick(ctx, member: discord.Member, *, reason: str = "No reason provided"):
    if not can_act(ctx, member):
        return await done(ctx, "❌ I can't act on that member.")
    await try_dm(ctx.guild, member, f"You were kicked from **{ctx.guild.name}**: {reason}")
    await member.kick(reason=f"{ctx.author}: {reason}")
    await done(ctx, f"👢 Kicked **{member}**.")
    await modlog(ctx.guild, "Kick", ctx.author, member, reason)


@bot.hybrid_command(description="Ban a user (works by ID too)")
@commands.has_permissions(ban_members=True)
async def ban(ctx, user: discord.User, *, reason: str = "No reason provided"):
    member = ctx.guild.get_member(user.id)
    if member and not can_act(ctx, member):
        return await done(ctx, "❌ I can't act on that member.")
    if member:
        await try_dm(ctx.guild, member, f"You were banned from **{ctx.guild.name}**: {reason}")
    await ctx.guild.ban(user, reason=f"{ctx.author}: {reason}", delete_message_days=0)
    await done(ctx, f"🔨 Banned **{user}**.")
    await modlog(ctx.guild, "Ban", ctx.author, user, reason, 0xE74C3C)


@bot.hybrid_command(description="Unban a user by ID")
@commands.has_permissions(ban_members=True)
async def unban(ctx, user: discord.User, *, reason: str = "No reason provided"):
    await ctx.guild.unban(user, reason=f"{ctx.author}: {reason}")
    await done(ctx, f"✅ Unbanned **{user}**.")
    await modlog(ctx.guild, "Unban", ctx.author, user, reason, 0x2ECC71)


@bot.hybrid_command(description="Warn a member")
@commands.has_permissions(moderate_members=True)
async def warn(ctx, member: discord.Member, *, reason: str = "No reason provided"):
    if not can_act(ctx, member):
        return await done(ctx, "❌ I can't act on that member.")
    w = db.g(ctx.guild.id)["warns"].setdefault(str(member.id), [])
    w.append({"mod": ctx.author.id, "reason": reason, "t": int(time.time())})
    await try_dm(ctx.guild, member, f"You were warned in **{ctx.guild.name}**: {reason}")
    await done(ctx, f"⚠️ Warned **{member}** (total {len(w)}).")
    await modlog(ctx.guild, f"Warn #{len(w)}", ctx.author, member, reason, 0xF1C40F)


@bot.hybrid_command(aliases=["warns"], description="View warnings")
@commands.has_permissions(moderate_members=True)
async def warnings(ctx, member: discord.Member):
    w = db.g(ctx.guild.id)["warns"].get(str(member.id), [])
    if not w:
        return await done(ctx, "✅ No warnings.")
    lines = [f"`{i+1}.` {x['reason']} — <@{x['mod']}> <t:{x['t']}:R>" for i, x in enumerate(w[-10:])]
    await done(ctx, f"**Warnings for {member}**\n" + "\n".join(lines),
               allowed_mentions=discord.AllowedMentions.none())


@bot.hybrid_command(description="Clear all warnings of a member")
@commands.has_permissions(moderate_members=True)
async def clearwarns(ctx, member: discord.Member):
    db.g(ctx.guild.id)["warns"].pop(str(member.id), None)
    await done(ctx, f"✅ Cleared warnings for **{member}**.")
    await modlog(ctx.guild, "Warnings cleared", ctx.author, member, color=0x2ECC71)


@bot.hybrid_command(aliases=["timeout"], description="Mute (timeout) a member. Duration e.g. 10m 2h 1d")
@commands.has_permissions(moderate_members=True)
async def mute(ctx, member: discord.Member, duration: str = "10m", *, reason: str = "No reason provided"):
    d = parse_dur(duration)
    if not d:
        return await done(ctx, "❌ Duration like `30s`, `10m`, `2h`, `1d`, `1w`.")
    if not can_act(ctx, member):
        return await done(ctx, "❌ I can't act on that member.")
    await member.timeout(d, reason=f"{ctx.author}: {reason}")
    await try_dm(ctx.guild, member, f"You were muted in **{ctx.guild.name}** for {duration}: {reason}")
    await done(ctx, f"🔇 Muted **{member}** for {duration}.")
    await modlog(ctx.guild, f"Mute ({duration})", ctx.author, member, reason)


@bot.hybrid_command(aliases=["untimeout"], description="Unmute a member")
@commands.has_permissions(moderate_members=True)
async def unmute(ctx, member: discord.Member):
    await member.timeout(None)
    await done(ctx, f"🔊 Unmuted **{member}**.")
    await modlog(ctx.guild, "Unmute", ctx.author, member, color=0x2ECC71)


@bot.hybrid_command(aliases=["clear"], description="Delete messages (optionally only from one member)")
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
    await done(ctx, f"🧹 Deleted **{len(deleted)}** messages.")
    await modlog(ctx.guild, "Purge", ctx.author, ctx.author, f"{len(deleted)} messages in {ctx.channel.mention}",
                 0x95A5A6)


@bot.hybrid_command(description="Lock a channel")
@commands.has_permissions(manage_channels=True)
async def lock(ctx, channel: Optional[discord.TextChannel] = None, *, reason: str = "No reason provided"):
    ch = channel or ctx.channel
    ow = ch.overwrites_for(ctx.guild.default_role)
    ow.send_messages = False
    await ch.set_permissions(ctx.guild.default_role, overwrite=ow, reason=f"{ctx.author}: {reason}")
    await done(ctx, f"🔒 Locked {ch.mention}.")
    await modlog(ctx.guild, "Channel locked", ctx.author, ctx.author, f"{ch.mention} — {reason}", 0x95A5A6)


@bot.hybrid_command(description="Unlock a channel")
@commands.has_permissions(manage_channels=True)
async def unlock(ctx, channel: Optional[discord.TextChannel] = None):
    ch = channel or ctx.channel
    ow = ch.overwrites_for(ctx.guild.default_role)
    ow.send_messages = None
    await ch.set_permissions(ctx.guild.default_role, overwrite=ow)
    await done(ctx, f"🔓 Unlocked {ch.mention}.")
    await modlog(ctx.guild, "Channel unlocked", ctx.author, ctx.author, ch.mention, 0x2ECC71)


@bot.hybrid_command(aliases=["nickname"], description="Change (or reset) a member's nickname")
@commands.has_permissions(manage_nicknames=True)
async def nick(ctx, member: discord.Member, *, nickname: Optional[str] = None):
    if not can_act(ctx, member) and member != ctx.author:
