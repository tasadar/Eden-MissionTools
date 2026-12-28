"""Private Eden bridge. Never include recorder evidence in the source distribution."""
import re
import brief
import recorder_inputs as inputs


def prepare(folder, source, state, identity, index_only):
    base = folder.parents[1]
    row = dict(run=folder.name, usable=False, notes=[], observed={}, evidence={})
    mid = identity['missionId'] if identity else 0
    if identity and identity.get('category') == 'regular':
        if not index_only:
            brief.build(folder, mid, prepared=row, identity=identity)
        return state, identity
    if identity and identity.get('agentId'):
        identity = dict(identity)
        # Preserve the server's label grammar. Its title does not include the stage suffix.
        title = re.sub(r' \(\d+ of \d+\)$', '', identity['title'])
        identity['title'] = title
        identity['label'] = (f"{title} ({identity['stage']} of {identity['total']}), "
                             f"{identity['agent']} ({identity['agentId']}), {mid}")
        if source == 'TQ':
            definitions = {m['missionId']: m for m in brief.load(brief.MANIFEST)['missions']}
            try:
                inputs._attempt(base, row, identity['label'], definitions)
            except inputs.Unsupported as exc:
                row.update(usable=False, observed={}, evidence={})
                row['notes'].append(str(exc))
                state = 'review'
            if not re.fullmatch(r'TQ-\d+', folder.name):
                state = 'review'
    else:
        row['notes'].append('Check the title, stage and agent in the mission window.')
        state = 'review'
    if index_only:
        if brief.load(folder/'agent.json').get('missionId') != (mid or None):
            raise ValueError('Cached mission differs. Use --reports-only')
    else:
        brief.build(folder, mid, prepared=row, identity=identity if identity and identity.get('agentId') else None)
    return state, identity


def record_error(folder,exc):
    import traceback
    try:
        with (folder/'analysis.log').open('a',encoding='utf8') as stream:
            traceback.print_exception(exc,file=stream)
    except OSError:
        pass
