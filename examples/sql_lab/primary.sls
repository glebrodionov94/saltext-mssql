{% set lab = pillar.get('sql_lab', {}) %}
{% if lab.get('allow_ag') is sameas true and grains['id'] == lab.primary
      and lab.primary != lab.secondary and lab.validation not in [lab.primary, lab.secondary]  %}
lab_group:
  win_mssql_ag.present:
    - name: {{ lab.group | tojson }}
    - instance_name: {{ lab.instance | tojson }}
    - settings:
        endpoint_url: {{ lab.primary_url | tojson }}
        availability_mode: SYNCHRONOUS_COMMIT
        failover_mode: MANUAL
lab_partner:
  win_mssql_ag_replica.present:
    - name: {{ lab.partner | tojson }}
    - group: {{ lab.group | tojson }}
    - instance_name: {{ lab.instance | tojson }}
    - settings:
        endpoint_url: {{ lab.secondary_url | tojson }}
        availability_mode: SYNCHRONOUS_COMMIT
        failover_mode: MANUAL
    - require:
      - win_mssql_ag: lab_group
{% else %}
lab_denied:
  test.fail_without_changes:
    - name: Check host identity and explicit authorization
{% endif %}
