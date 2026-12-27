lab_incident:
  runner.event.send:
    - args:
      - tag: sql_lab/observed/incident
      - data:
          status: incident
