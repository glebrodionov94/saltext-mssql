{% set lab = pillar.get('sql_lab', {}) %}
{% if lab.get('allow_restore') is sameas true and grains['id'] == lab.validation
      and lab.primary != lab.secondary and lab.validation not in [lab.primary, lab.secondary] and lab.restore_as | lower != lab.database | lower %}
{% set target = salt['win_mssql.database_info'](name=lab.restore_as, instance_name=lab.instance, include_files=false) %}
{% if target.get('result') is sameas true and target.get('exists') is sameas false %}
lab_verify:
  module.run:
    - win_mssql_backup.verify_backup:
      - instance_name: {{ lab.instance | tojson }}
      - source: {{ lab.source | tojson }}
      - checksum: true
      - timeout: 600
lab_restore:
  module.run:
    - win_mssql_backup.restore_database:
      - instance_name: {{ lab.instance | tojson }}
      - name: {{ lab.restore_as | tojson }}
      - source: {{ lab.source | tojson }}
      - confirm: true
      - replace: false
      - timeout: 600
    - require:
      - module: lab_verify
{% else %}
lab_existing_target:
  test.fail_without_changes:
    - name: Restore target must be known absent
{% endif %}
{% else %}
lab_denied:
  test.fail_without_changes:
    - name: Check host identity and explicit authorization
{% endif %}
