"""GSP workbook summaries and SCDPS VRU comparison at /dash/gsp-crashes.

The workbook contains overlapping aggregate tables, not crash-level records.
Only leaf counts are stored; percentages and totals are derived per table.
"""
from calendar import month_name
from pathlib import Path

import meerschaum as mrsm
from meerschaum.plugins import dash_plugin, web_page

__version__ = '0.1.0'
required = ['pandas', 'openpyxl', 'plotly']

SUMMARY_PIPE = mrsm.Pipe('plugin:gsp-crashes', 'summary', instance='sql:bwg')
SCOPE = 'Greenville and Spartanburg counties, SC'
NOTE = (
    'Source: GSP Crash Data.xlsx, Fatals sheet; fatal pedestrians, 2015–2024; '
    'Greenville and Spartanburg counties combined. Each summary describes the same '
    'reported population. Do not add counts across summaries. Monthly counts pool '
    'all ten years and cannot be filtered by year. “None Noted” is the source’s '
    'crosswalk label; it does not establish that no crosswalk existed. '
    'The workbook provides no individual crash locations or county breakdown.'
)


def register(pipe):
    return {
        'schema': 'Ped', 'target': 'gsp_crash_summary',
        'columns': {'primary': 'summary_id'},
        'static': True, 'upsert': True,
        'dtypes': {
            **{key: 'string' for key in [
                'summary_id', 'summary', 'period_type', 'time_of_day',
                'intersection', 'crosswalk', 'scope', 'source_file', 'source_sheet',
                'source_cell',
            ]},
            **{key: 'int' for key in ['period', 'count', 'year_start', 'year_end']},
        },
    }


def workbook_path(pipe=None):
    """Allow a configured file; otherwise use the shared BWG data directory."""
    from meerschaum.config import get_config
    configured = (pipe.parameters if pipe is not None else {}).get('source_path')
    if configured:
        return Path(configured).expanduser().resolve()
    if get_config('plugins', 'bwg', 'data_path', warn=False):
        return mrsm.Plugin('bwg').module.get_data_path() / 'GSP Crash Data.xlsx'
    return Path(__file__).resolve().parents[1] / 'data' / 'GSP Crash Data.xlsx'


def parse_workbook(path):
    """Read the five count tables, verifying all published count subtotals.

    Fixed cell positions are deliberate: this is a formatted report. Unexpected
    headers or inconsistent counts fail ingestion instead of silently shifting data.
    Rounded percentage tables are redundant and are not ingested as observations.
    """
    import openpyxl
    import pandas as pd

    path = Path(path)
    workbook = openpyxl.load_workbook(path, data_only=True, read_only=True)
    rows = []
    try:
        sheet = workbook['Fatals']
        years = list(range(2015, 2025))
        months = list(month_name)[1:]
        if 'Fatal, Ped' not in str(sheet['G4'].value):
            raise ValueError('Unexpected population in Fatals!G4.')

        def count(row, col):
            value = sheet.cell(row, col).value
            if isinstance(value, bool) or not isinstance(value, (float, int)) or value < 0 or int(value) != value:
                raise ValueError(f'Invalid count at {sheet.cell(row, col).coordinate}: {value!r}')
            return int(value)

        def expect(row, col, value):
            actual = sheet.cell(row, col).value
            if actual != value:
                raise ValueError(f'Unexpected value at {sheet.cell(row, col).coordinate}: {actual!r}; expected {value!r}')

        def block(summary, period_type, header_row, first_col, periods, specs, total_row):
            for index, period in enumerate(periods):
                expect(header_row, first_col + index, period)
            total_col = first_col + len(periods)
            expect(header_row, total_col, 'Total')
            block_rows = []
            for row, label_col, label, dimensions in specs:
                expect(row, label_col, label)
                values = [count(row, first_col + i) for i in range(len(periods))]
                if sum(values) != count(row, total_col):
                    raise ValueError(f'Row total mismatch in {summary}, row {row}.')
                for index, value in enumerate(values):
                    period = periods[index]
                    period_number = months.index(period) + 1 if period_type == 'month' else period
                    dims = {'time_of_day': 'All', 'intersection': 'All', 'crosswalk': 'All', **dimensions}
                    record = {
                        'summary_id': '|'.join(map(str, [summary, period_type, period_number, *dims.values()])),
                        'summary': summary, 'period_type': period_type, 'period': period_number,
                        **dims, 'count': value, 'year_start': 2015, 'year_end': 2024,
                        'scope': SCOPE, 'source_file': path.name, 'source_sheet': 'Fatals',
                        'source_cell': sheet.cell(row, first_col + index).coordinate,
                    }
                    block_rows.append(record)
            for index in range(len(periods)):
                total = sum(r['count'] for r in block_rows if r['period'] == (index + 1 if period_type == 'month' else periods[index]))
                if total != count(total_row, first_col + index):
                    raise ValueError(f'Column total mismatch in {summary}, period {periods[index]}.')
            if sum(r['count'] for r in block_rows) != count(total_row, total_col):
                raise ValueError(f'Grand total mismatch in {summary}.')
            rows.extend(block_rows)

        for kind, first_col, label_col in [('year', 4, 3), ('month', 18, 17)]:
            time_col = label_col - 1
            expect(7, time_col, 'Daytime')
            expect(10, time_col, 'Nighttime')
            for row in (9, 12, 15):
                expect(row, label_col, 'Total')
            block('time_intersection', kind, 6, first_col, years if kind == 'year' else months, [
                (row, label_col, intersection, {'time_of_day': tod, 'intersection': intersection})
                for row, tod, intersection in [
                    (7, 'Daytime', 'At Intersection'), (8, 'Daytime', 'Not At Intersection'),
                    (10, 'Nighttime', 'At Intersection'), (11, 'Nighttime', 'Not At Intersection'),
                ]
            ], 15)
            # Check the intermediate subtotal rows too.
            for col in range(first_col, first_col + (11 if kind == 'year' else 13)):
                for a, b, total in [(7, 8, 9), (10, 11, 12), (7, 10, 13), (8, 11, 14)]:
                    if count(a, col) + count(b, col) != count(total, col):
                        raise ValueError(f'Intermediate subtotal mismatch at row {total}, column {col}.')

        for kind, first_col, label_col in [('year', 3, 2), ('month', 17, 16)]:
            block('crosswalk', kind, 31, first_col, years if kind == 'year' else months, [
                (32, label_col, 'None Noted', {'crosswalk': 'None Noted'}),
                (33, label_col, 'Yes', {'crosswalk': 'Yes'}),
            ], 34)
        block('time_crosswalk', 'all', 45, 3, ['Daytime', 'Nighttime'], [
            (46, 2, 'None Noted', {'crosswalk': 'None Noted'}),
            (47, 2, 'Yes', {'crosswalk': 'Yes'}),
        ], 48)
        # The last block's columns are a time dimension, not calendar periods.
        for record in rows:
            if record['summary'] == 'time_crosswalk':
                record['time_of_day'] = record['period']
                record['period'] = 0
                record['summary_id'] = f"time_crosswalk|all|{record['time_of_day']}|{record['crosswalk']}"
        frame = pd.DataFrame(rows)
        annual = frame[(frame.summary == 'time_intersection') & (frame.period_type == 'year')]
        for summary in frame.summary.unique():
            for kind in frame[frame.summary == summary].period_type.unique():
                subset = frame[(frame.summary == summary) & (frame.period_type == kind)]
                if subset['count'].sum() != annual['count'].sum():
                    raise ValueError(f'Population totals differ for {summary}/{kind}.')
                if summary == 'crosswalk':
                    reference = frame[(frame.summary == 'time_intersection') & (frame.period_type == kind)]
                    if not subset.groupby('period')['count'].sum().equals(reference.groupby('period')['count'].sum()):
                        raise ValueError(f'Period totals differ for crosswalk/{kind}.')
        time_crosswalk = frame[frame.summary == 'time_crosswalk']
        if not time_crosswalk.groupby('time_of_day')['count'].sum().equals(annual.groupby('time_of_day')['count'].sum()):
            raise ValueError('Time-of-day marginals differ.')
        crosswalk = frame[(frame.summary == 'crosswalk') & (frame.period_type == 'year')]
        if not time_crosswalk.groupby('crosswalk')['count'].sum().equals(crosswalk.groupby('crosswalk')['count'].sum()):
            raise ValueError('Crosswalk marginals differ.')
        return frame
    finally:
        workbook.close()


def fetch(pipe, **kwargs):
    # Always read the whole aggregate report: no incremental datetime watermark.
    return parse_workbook(workbook_path(pipe))


def load_vru_comparison():
    """Count distinct fatal crashes, not the crash-wide persons_killed sum.

    The latter may include people other than the pedestrian/cyclist involved.
    Schema and table names come from the existing pedestrian-deaths project.
    Missing years stay missing; they are never filled with zero observations.
    """
    import pandas as pd
    from meerschaum.utils.sql import sql_item_name
    frames = []
    for location, label in [('pedestrian', 'SCDPS · Greenville · pedestrian fatal crashes'),
                            ('vulnerable', 'SCDPS · Greenville · VRU fatal crashes')]:
        pipe = mrsm.Pipe('sql:bwg', 'fatalities', location, instance='sql:bwg')
        if not pipe.exists():
            raise RuntimeError(f'{pipe} is unavailable.')
        table = sql_item_name(pipe.target, 'postgresql', schema=pipe.parameters.get('schema', 'Ped'))
        frame = pipe.instance_connector.read(f'''
            SELECT EXTRACT(YEAR FROM "timestamp" AT TIME ZONE 'America/New_York')::int AS period,
                   COUNT(DISTINCT crash_number)::bigint AS count
            FROM {table}
            WHERE "timestamp" >= TIMESTAMPTZ '2015-01-01 00:00 America/New_York'
              AND "timestamp" < TIMESTAMPTZ '2025-01-01 00:00 America/New_York'
            GROUP BY 1 ORDER BY 1
        ''')
        if frame is None:
            raise RuntimeError(f'Could not read {pipe}.')
        frame['series'] = label
        frames.append(frame)
    return pd.concat(frames, ignore_index=True)


def build_figures(frame, period_type='year', summary='time_intersection', percent=False):
    """Plot exactly one aggregate grain at a time."""
    import plotly.express as px
    data = frame[(frame.summary == summary) & (frame.period_type == period_type)].copy()
    if summary == 'time_intersection':
        data['series'] = data.time_of_day + ' · ' + data.intersection
    elif summary == 'crosswalk':
        data['series'] = data.crosswalk.map({'Yes': 'Marked crosswalk', 'None Noted': 'None Noted'})
    else:
        data['series'] = data.crosswalk.map({'Yes': 'Marked crosswalk', 'None Noted': 'None Noted'})
    share_group = 'time_of_day' if summary == 'time_crosswalk' else 'period'
    data['share'] = data['count'] / data.groupby(share_group)['count'].transform('sum').replace(0, float('nan')) * 100
    data = data.sort_values('period')
    data['label'] = data.period.map(lambda m: month_name[m]) if period_type == 'month' else data.period.astype(str)
    x = 'time_of_day' if summary == 'time_crosswalk' else 'label'
    fig = px.bar(data, x=x, y='share' if percent else 'count', color='series',
                 custom_data=['count', 'share'], barmode='stack',
                 color_discrete_sequence=['#A3CF1F', '#577DAB', '#E67E22', '#C8102E'])
    fig.update_traces(hovertemplate='%{x}<br>Count: %{customdata[0]}<br>Share: %{customdata[1]:.1f}%<extra>%{fullData.name}</extra>')
    fig.update_layout(template='plotly_dark', paper_bgcolor='#161b22', plot_bgcolor='#161b22',
                      xaxis_title='Time of day' if summary == 'time_crosswalk' else period_type.title(),
                      yaxis_title='Share (%)' if percent else 'Reported fatal pedestrian count',
                      legend_title_text='', margin=dict(l=50, r=20, t=25, b=50), height=460)
    return fig


def public_dash_plugin(function):
    """Use explicit public callbacks on newer Meerschaum; support prod 4.1.x."""
    from inspect import signature
    decorator = dash_plugin(public=True) if 'public' in signature(dash_plugin).parameters else dash_plugin
    return decorator(function)


@public_dash_plugin
def init_dash(dash_app):
    from dash import html, dcc, Input, Output
    import plotly.express as px

    @web_page('gsp-crashes', login_required=False, skip_navbar=True,
              page_group='Bike Walk Greenville')
    def page_layout():
        return html.Main([
            html.P('BIKE WALK GREENVILLE', style={'color': '#A3CF1F', 'letterSpacing': '0.16em'}),
            html.H1('Fatal pedestrian crashes'),
            html.P('Greenville + Spartanburg · 2015–2024'),
            html.P(NOTE, style={'maxWidth': '1000px', 'color': '#b9c4d0'}),
            html.A('Open the existing VRU map ↗', href='/dash/vru', target='_blank'),
            dcc.Location(id='gsp-location'),
            html.Div(id='gsp-status', role='status', style={'margin': '20px 0'}),
            dcc.Store(id='gsp-data'),
            html.Div([
                html.Div([html.Label('Time grouping', htmlFor='gsp-period'),
                          dcc.Dropdown(id='gsp-period', options=[{'label': 'Year', 'value': 'year'},
                                       {'label': 'Month · all years pooled', 'value': 'month'}], value='year', clearable=False)], style={'flex': '1 1 240px'}),
                html.Div([html.Label('Summary', htmlFor='gsp-summary'),
                          dcc.Dropdown(id='gsp-summary', options=[
                              {'label': 'Time of day × intersection', 'value': 'time_intersection'},
                              {'label': 'Marked crosswalk', 'value': 'crosswalk'},
                          ], value='time_intersection', clearable=False)], style={'flex': '1 1 240px'}),
                dcc.Checklist(id='gsp-percent', options=[{'label': ' Show percentages', 'value': 'percent'}], value=[]),
            ], style={'display': 'flex', 'flexWrap': 'wrap', 'gap': '20px', 'alignItems': 'center'}),
            dcc.Loading(dcc.Graph(id='gsp-chart', config={'displaylogo': False})),
            html.H2('Time of day × marked crosswalk'),
            html.P('All years combined; the workbook does not provide this breakdown by year or month.'),
            dcc.Graph(id='gsp-crosswalk-chart', config={'displaylogo': False}),
            html.H2('Compare with the existing SCDPS / VRU project'),
            html.P('The workbook reports fatal pedestrians across two counties. SCDPS series count distinct '
                   'Greenville County crashes involving a pedestrian (or any VRU) where someone died; '
                   'the person killed may be another road user. VRU includes cyclists. '
                   'These populations overlap and cannot be added or treated as equivalent.'),
            html.Div(id='gsp-vru-status', role='status'),
            dcc.Graph(id='gsp-vru-chart', config={'displaylogo': False}),
            html.Button('Download normalized workbook counts (CSV)', id='gsp-export', n_clicks=0),
            dcc.Download(id='gsp-download'),
        ], style={'background': '#101419', 'color': '#eef2f6', 'minHeight': '100vh',
                  'padding': 'clamp(18px, 4vw, 56px)', 'fontFamily': 'system-ui, sans-serif',
                  'colorScheme': 'dark'})

    @dash_app.callback(Output('gsp-data', 'data'), Output('gsp-status', 'children'),
                       Output('gsp-vru-chart', 'figure'), Output('gsp-vru-status', 'children'),
                       Input('gsp-location', 'pathname'))
    def load_page(_pathname):
        import pandas as pd
        empty = px.bar(template='plotly_dark')
        try:
            if not SUMMARY_PIPE.exists():
                raise RuntimeError('Workbook summary pipe has not been synced.')
            frame = SUMMARY_PIPE.get_data()
            if frame is None or frame.empty:
                raise RuntimeError('Workbook summary table is empty.')
        except Exception:
            return [], 'Workbook data unavailable. Sync plugin:gsp-crashes / summary on sql:bwg.', empty, ''
        annual = frame[(frame.summary == 'time_intersection') & (frame.period_type == 'year')]
        total = int(annual['count'].sum())
        night = int(annual.loc[annual.time_of_day == 'Nighttime', 'count'].sum())
        outside = int(annual.loc[annual.intersection == 'Not At Intersection', 'count'].sum())
        status = f'{total:,} reported · {night / total:.1%} nighttime · {outside / total:.1%} not at intersections' if total else 'No reported counts.'
        comparison = annual.groupby('period', as_index=False)['count'].sum()
        comparison['series'] = 'Workbook · Greenville + Spartanburg · fatal pedestrians'
        comparison_status = ''
        try:
            vru = load_vru_comparison()
            comparison = pd.concat([comparison, vru], ignore_index=True)
            coverage = '; '.join(f"{series}: {int(part.period.min())}–{int(part.period.max())}" for series, part in vru.groupby('series'))
            comparison_status = f'Available SCDPS years within 2015–2024: {coverage}.' if coverage else 'No SCDPS records available for 2015–2024.'
        except Exception:
            comparison_status = 'SCDPS / VRU comparison unavailable. Check the existing pedestrian-deaths pipes.'
        fig = px.bar(comparison.sort_values('period'), x='period', y='count', color='series',
                     barmode='group', template='plotly_dark',
                     color_discrete_sequence=['#C8102E', '#A3CF1F', '#E67E22'])
        fig.update_layout(xaxis=dict(title='Year', dtick=1), yaxis_title='Reported count (see population definitions)',
                          legend=dict(title='', orientation='h', y=-0.25), height=500)
        return frame.to_dict('records'), status, fig, comparison_status

    @dash_app.callback(Output('gsp-chart', 'figure'), Output('gsp-crosswalk-chart', 'figure'),
                       Input('gsp-data', 'data'), Input('gsp-period', 'value'),
                       Input('gsp-summary', 'value'), Input('gsp-percent', 'value'))
    def update_charts(records, period, summary, percent):
        import pandas as pd
        if not records:
            return px.bar(template='plotly_dark'), px.bar(template='plotly_dark')
        frame = pd.DataFrame(records)
        return (build_figures(frame, period, summary, 'percent' in (percent or [])),
                build_figures(frame, 'all', 'time_crosswalk', 'percent' in (percent or [])))

    @dash_app.callback(Output('gsp-download', 'data'), Input('gsp-export', 'n_clicks'),
                       prevent_initial_call=True)
    def export_counts(_clicks):
        frame = SUMMARY_PIPE.get_data()
        return dcc.send_data_frame(frame.to_csv, 'gsp-crash-summary.csv', index=False)
