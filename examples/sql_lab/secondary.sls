{% set lab = pillar.get('sql_lab', {}) %}
{% if lab.get('allow_ag') is sameas true and grains['id'] == lab.secondary
      and lab.primary != lab.secondary and lab.validation not in [lab.primary, lab.secondary]  %}
lab_visible:
  win_mssql_ag.ready:
    - name: {{ lab.group | tojson }}
    - instance_name: {{ lab.instance | tojson }}
lab_join:
  win_mssql_ag.joined:
    - name: {{ lab.group | tojson }}
    - instance_name: {{ lab.instance | tojson }}
    - require:
      - win_mssql_ag: lab_visible
lab_role:
  win_mssql_ag.ready:
    - name: {{ lab.group | tojson }}
    - instance_name: {{ lab.instance | tojson }}
    - role: SECONDARY
    - require:
      - win_mssql_ag: lab_join
{% else %}
lab_denied:
  test.fail_without_changes:
    - name: Check host identity and explicit authorization
{% endif %}
