``saltext-mssql``: Manage local SQL Server instances with Salt
==============================================================

The Windows Minion manages an installed Database Engine on its own host.
The Master coordinates Minions; it does not connect to SQL Server.

Start with :doc:`topics/support` to check the evidence for your environment.
Review :doc:`topics/operations` before applying changes. A documented API
is not proof that a particular deployment has passed a live test.

.. toctree::
   :maxdepth: 1
   :caption: Getting started

   topics/support
   topics/installation
   topics/architecture
   topics/migration
   topics/feature-matrix
   topics/examples

.. toctree::
   :maxdepth: 1
   :caption: Administration

   topics/operations
   topics/agent-mail
   topics/tempdb
   topics/instance-diagnostics
   topics/security
   topics/query
   topics/principals
   topics/permissions
   topics/audit
   topics/configuration
   topics/instance-settings
   topics/windows-host
   topics/storage
   topics/discovery
   topics/backup
   topics/databases
   topics/database-mail
   topics/rs-backup
   topics/release-status
   topics/rs-retirement
   topics/packaging
   topics/host-tls
   topics/ag-readiness
   topics/rs-web
   topics/rs-package
   topics/rs-ops
   topics/rs-keys
   topics/rs-identity
   topics/rs-catalog
   topics/routing
   topics/network
   topics/scripts
   topics/identity
   topics/fci
   topics/database-options
   topics/audit-options
   topics/snapshots
   topics/sizing
   topics/media
   topics/facts
   topics/database-state

.. toctree::
   :maxdepth: 1
   :caption: Automation and recovery

   topics/agent
   topics/agent-jobs
   topics/backup-policy
   topics/restore
   topics/always-on
   topics/distribution-reporting
   topics/monitoring
   topics/fleet

.. toctree::
   :maxdepth: 1
   :caption: Qualification

   topics/loader-checks
   topics/native-qualification
   topics/lab-gates
   coverage/README

.. toctree::
   :maxdepth: 1
   :caption: API reference

   ref/modules/index
   ref/states/index
   ref/grains/index
   ref/beacons/index
   ref/runners/index
   ref/returners/index
   ref/utils/index
   changelog

* :ref:`genindex`
* :ref:`modindex`
* :ref:`search`
