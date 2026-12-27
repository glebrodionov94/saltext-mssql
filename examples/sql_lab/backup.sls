{% set lab = pillar.get('sql_lab', {}) %}
{% if lab.get('allow_backup') is sameas true and grains['id'] == lab.primary
      and lab.primary != lab.secondary and lab.validation not in [lab.primary, lab.secondary]  %}
lab_primary_role:
  win_mssql_ag.ready:
    - name: {{ lab.group | tojson }}
    - instance_name: {{ lab.instance | tojson }}
    - role: PRIMARY
    - retry_count: 1
lab_copy:
  module.run:
    - win_mssql_backup.backup_database:
      - instance_name: {{ lab.instance | tojson }}
      - name: {{ lab.database | tojson }}
      - destination: {{ lab.destination | tojson }}
      - copy_only: true
      - checksum: true
      - timeout: 600
    - require:
      - win_mssql_ag: lab_primary_role
lab_verify:
  module.run:
    - win_mssql_backup.verify_backup:
      - instance_name: {{ lab.instance | tojson }}
      - source: {{ lab.destination | tojson }}
      - checksum: true
      - timeout: 600
    - require:
      - module: lab_copy
{% else %}
lab_denied:
  test.fail_without_changes:
    - name: Check host identity and explicit authorization
{% endif %}
