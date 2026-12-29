import hermetic  # noqa: F401  # must precede anything that reads HOME or PATH
import io, json, runpy, tempfile, unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

m = runpy.run_path(str(Path(__file__).resolve().parent.parent / 'scripts/helio_beta_commands.py'))

COG = '''
import interactions as ipy
MATCH_CHANNEL = 1
LOG_CHANNEL = 2

async def find_match(ctx):
    return await Match.find_one(Match.thread == str(ctx.channel.id))

class Matches(ipy.Extension):
    base = ipy.SlashCommand(name="match", description="")
    base_group = base.group(name="base", description="")

    @base.subcommand(sub_cmd_name="queue")
    async def queue(self, ctx):
        channel = await self.bot.fetch_channel(MATCH_CHANNEL)
        await ctx.channel.send("queued")
        await self.log(ctx)

    async def log(self, ctx):
        await (await self.bot.fetch_channel(LOG_CHANNEL)).send(str(ctx.channel.id))

    @base_group.subcommand(sub_cmd_name="submit")
    async def submit(self, ctx):
        await self.lookup(ctx)

    async def lookup(self, ctx):
        return await find_match(ctx)

    @base.subcommand(sub_cmd_name="resubmit")
    async def resubmit(self, ctx):
        if "x" not in ctx.channel.name:
            return

    @ipy.slash_command(name="self", sub_cmd_name="store")
    @ipy.check(is_automatic_match_thread_member)
    async def store(self, ctx):
        pass

    other_group = base.group(name="delete", description="")

    @other_group.subcommand(sub_cmd_name="match")
    async def delete_match(self, ctx):
        pass

    other_group = base.group(name="export", description="")

    @other_group.subcommand(sub_cmd_name="match")
    async def export_match(self, ctx):
        pass

    @ipy.slash_command(name="help")
    async def help(self, ctx):
        pass
'''


GROUPS = '''
import interactions as ipy
base = ipy.SlashCommand(name="base", description="")
set_group = base.group(name="set", description="")
'''

MIXINS = '''
from elo_bot.extensions.base.groups import base
import elo_bot.extensions.base.groups as groups
from elo_bot.extensions.base import groups as same_groups

class Search:
    @base.subcommand(sub_cmd_name="find")
    async def find(self, ctx):
        if ctx.channel.id != 1:
            return

class Settings:
    set_group = groups.set_group

    @set_group.subcommand(sub_cmd_name="name")
    async def rename(self, ctx):
        pass

    @same_groups.set_group.subcommand(sub_cmd_name="image")
    async def image(self, ctx):
        pass
'''


class ClassifyTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        extensions = Path(self.dir.name) / 'elo_bot/extensions'
        (extensions / 'base').mkdir(parents=True)
        (extensions / 'matches.py').write_text(COG)
        (extensions / 'base/groups.py').write_text(GROUPS)
        (extensions / 'base/mixins.py').write_text(MIXINS)
        # Newer syntax than the running python3 understands (here simply invalid) must not stop the scan.
        (extensions / 'newer.py').write_text('type Json = dict[str, "Json"] |\n')
        (extensions / 'latin.py').write_bytes('NAME = "Zoë"\n'.encode('latin-1'))  # undecodable as UTF-8
        self.result = m['classify'](Path(self.dir.name))

    def tearDown(self):
        self.dir.cleanup()

    def test_channel_comparisons_bind_a_command_and_destinations_do_not(self):
        bound = {path for path, why in self.result.items() if why}
        self.assertEqual(set(self.result), {'match queue', 'match base submit', 'match resubmit', 'self store', 'help', 'match delete match', 'match export match',
                                            'base find', 'base set name', 'base set image'})
        self.assertEqual(bound, {'match base submit', 'match resubmit', 'self store', 'base find'})
        self.assertIn('in find_match', self.result['match base submit'][0])

    def test_placement_reads_bound_anywhere_and_unknown_from_the_code(self):
        table = {'match resubmit': '</match resubmit:1>', 'help': '</help:2>', 'gone': '</gone:3>'}
        placed = m['placement'](table, Path(self.dir.name))
        self.assertEqual([placed[p]['where'] for p in ('match resubmit', 'help', 'gone')], ['bound', 'anywhere', 'unknown'])

    def test_placement_cache_tracks_content_even_for_already_dirty_files(self):
        source = Path(self.dir.name)
        placement = m['placement_reasons']
        with patch.object(Path, 'home', return_value=source):
            self.assertEqual(placement(source), self.result)
            with patch.dict(placement.__globals__, classify=lambda *a, **kw: self.fail('unexpected parse')):
                self.assertEqual(placement(source), self.result)
            (source / 'elo_bot/extensions/matches.py').write_text('')
            self.assertNotEqual(placement(source), self.result)
            (source / '.cache/helio/command-placement.json').write_text('{')
            self.assertEqual(placement(source), m['classify'](source))

    def test_a_bound_command_is_posted_with_a_warning_and_unknown_names_are_suggested(self):
        """The code reading only guesses: /match submit looked bound because it refuses inside Final threads alone."""
        table = {'match base submit': {'mention': '</match base submit:1>', 'where': 'bound', 'why': ['compares x']}}
        calls = []

        def call(*a, **_k):
            calls.append(a[1:3])
            return {'id': '5', 'guild_id': '7'}
        out = io.StringIO()
        with patch.dict(m['mention'].__globals__, {'call': call}), redirect_stdout(out):
            m['mention']('t', Path(self.dir.name), table, '10', 'match base submit', '10')
            with self.assertRaisesRegex(m['CommandsError'], 'did you mean /match base submit'):
                m['mention']('t', Path(self.dir.name), table, '10', 'match base submt', '10')
        self.assertIn(('POST', '/channels/10/messages'), calls)
        self.assertIn('may only work in the channel it belongs to (compares x)', json.loads(out.getvalue())['warning'])


class RegistrationTests(unittest.TestCase):
    def test_grouped_options_and_mentions_use_the_same_guild_override(self):
        option = {'name': 'player', 'type': 6, 'required': True}
        responses = {
            '/oauth2/applications/@me': {'id': '1'},
            '/channels/10': {'guild_id': '2'},
            '/applications/1/commands': [{'id': '3', 'name': 'match'}, {'id': '4', 'name': 'help'}],
            '/applications/1/guilds/2/commands': [
                {'id': '5', 'name': 'match', 'options': [
                    {'type': 2, 'name': 'base', 'options': [{'type': 1, 'name': 'scout', 'options': [option]}]},
                    {'type': 1, 'name': 'queue'}]},
                {'id': '6', 'name': 'help', 'type': 2}],
        }
        with patch.dict(m['collect'].__globals__, {'call': lambda token, method, path: responses.pop(path)}):
            mentions, fields = m['collect']('t', '10')
        self.assertEqual(mentions, {'help': '</help:4>', 'match base scout': '</match base scout:5>',
                                    'match queue': '</match queue:5>'})
        self.assertEqual(fields, {'help': [], 'match base scout': [option], 'match queue': []})


class TokenTests(unittest.TestCase):
    def test_a_token_that_is_not_elo_betas_is_refused_before_any_command_is_posted(self):
        """2026-12-08 review: QA read BOT_BETA_TOKEN without the launcher's identity check."""
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            (home / '.dori/elobot').mkdir(parents=True)
            (home / '.dori/elobot/beta.env').write_text('BOT_BETA_TOKEN=pasted\n')
            for bot, refused in (('1245032861245898783', False), ('1212767017917218876', True)):
                calls = []
                fake = lambda token, method, path, *a, bot=bot, **k: calls.append(path) or {'id': bot}
                with self.subTest(bot=bot), patch.dict(m['beta_token'].__globals__, {'call': fake}), \
                        patch.dict('os.environ', {'HELIO_BETA_BOT_ID': '1245032861245898783'}):
                    if refused:
                        with self.assertRaisesRegex(m['CommandsError'], 'not Elo Beta'):
                            m['beta_token'](home)
                    else:
                        self.assertEqual(m['beta_token'](home), 'pasted')
                    self.assertEqual(calls, ['/users/@me'])


class PasteTests(unittest.TestCase):
    def test_paste_text_is_encoded_as_a_javascript_string(self):
        expression = m['paste_expression']('a\'b"c\\n</script>')
        self.assertIn(json.dumps('a\'b"c\\n</script>'), expression)
        self.assertTrue(expression.startswith('(()=>{') and expression.endswith('})()'))


if __name__ == '__main__':
    unittest.main()
