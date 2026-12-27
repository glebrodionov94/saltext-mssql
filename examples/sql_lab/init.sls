{% set lab = pillar.get('sql_lab', {}) %}
{% set databases = lab.get('databases', {}).get(grains['id'], {}) %}
{% if lab.get('allow_formula') is sameas true and databases %}
{% for instance, database in databases.items() %}
lab_database_{{ loop.index }}:
  win_mssql_database.present:
    - name: {{ database | tojson }}
    - instance_name: {{ instance | tojson }}
{% endfor %}
{% else %}
lab_formula_denied:
  test.fail_without_changes:
    - name: Explicit formula approval and a local database map are required
{% endif %}
