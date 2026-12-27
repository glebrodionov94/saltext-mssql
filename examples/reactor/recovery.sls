lab_recovery:
  runner.event.send:
    - args:
      - tag: sql_lab/observed/recovery
      - data:
          status: recovery
