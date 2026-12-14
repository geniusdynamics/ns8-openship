*** Settings ***
Library    SSHLibrary

*** Variables ***
# Any resolvable-looking name: the schema demands a dot, nothing resolves it.
${HOST}    openship.ns8-ci.test

*** Keywords ***
Dashboard answers through Traefik
    ${code} =    Execute Command    curl -k -s -o /dev/null -w '\%{http_code}' --max-time 30 --resolve ${HOST}:443:127.0.0.1 https://${HOST}/
    Should Match Regexp    ${code}    ^(2[0-9][0-9]|3[0-9][0-9]|401|403)$

API is healthy
    ${rc} =    Execute Command    runagent -m ${module_id} podman exec api node -e "fetch('http://127.0.0.1:4000/api/health').then(r=>process.exit(r.ok?0:1)).catch(()=>process.exit(1))"
    ...    return_rc=True  return_stdout=False
    Should Be Equal As Integers    ${rc}  0

PostgreSQL has its database
    ${output}  ${rc} =    Execute Command    runagent -m ${module_id} podman exec postgres-app psql -U openship -d openship -tAc "select count(*) from information_schema.tables where table_schema='public'"
    ...    return_rc=True
    Should Be Equal As Integers    ${rc}  0
    Should Not Be Equal As Integers    ${output.strip()}    0

Secrets are private
    ${output}  ${rc} =    Execute Command    runagent -m ${module_id} stat -c '\%a \%n' openship.env database.env api.env
    ...    return_rc=True
    Should Be Equal As Integers    ${rc}  0
    Should Be Equal    ${output}    600 openship.env\n600 database.env\n600 api.env

Mail public service is closed
    # No node firewall service of this instance and no ports for the pod
    ${rc} =    Execute Command    firewall-cmd --info-service=${module_id}
    ...    return_rc=True  return_stdout=False
    Should Not Be Equal As Integers    ${rc}    0
    ${services} =    Execute Command    firewall-cmd --list-services
    Should Not Contain    ${services}    ${module_id}
    ${rc} =    Execute Command    runagent -m ${module_id} grep '^MAIL_POD_PORTS=' environment
    ...    return_rc=True  return_stdout=False
    Should Not Be Equal As Integers    ${rc}    0

*** Test Cases ***
Check if OpenShip is installed correctly
    ${output}  ${rc} =    Execute Command    add-module ${IMAGE_URL} 1
    ...    return_rc=True
    Should Be Equal As Integers    ${rc}  0
    &{output} =    Evaluate    ${output}
    Set Suite Variable    ${module_id}    ${output.module_id}

Check if OpenShip can be configured
    ${rc} =    Execute Command
    ...    api-cli run module/${module_id}/configure-module --data '{"host":"${HOST}","http2https":true,"lets_encrypt":false,"openship_public_url":"https://${HOST}","trust_proxy":true,"mail_enabled":false,"enable_local_hosting":false}'
    ...    return_rc=True  return_stdout=False
    Should Be Equal As Integers    ${rc}  0

Check that mail off opens no public service
    # Mail is off by default: no firewall service, no published mail port
    Mail public service is closed

Check if the configuration reads back
    ${output}  ${rc} =    Execute Command    api-cli run module/${module_id}/get-configuration --data '{}'
    ...    return_rc=True
    Should Be Equal As Integers    ${rc}  0
    &{config} =    Evaluate    json.loads('''${output}''')    modules=json
    Should Be Equal    ${config.host}    ${HOST}
    Should Be True    ${config.http2https}
    Should Not Be True    ${config.lets_encrypt}
    Should Be Equal    ${config.openship_public_url}    https://${HOST}
    Should Be True    ${config.trust_proxy}
    Should Not Be True    ${config.mail_enabled}
    Should Not Be True    ${config.enable_local_hosting}

Check if additional domains round trip
    # Lower-case and deduplicate: one route per distinct domain
    ${rc} =    Execute Command
    ...    api-cli run module/${module_id}/configure-module --data '{"host":"${HOST}","http2https":true,"lets_encrypt":false,"additional_domains":["Extra.${HOST}","extra.${HOST}"]}'
    ...    return_rc=True  return_stdout=False
    Should Be Equal As Integers    ${rc}  0
    ${output}  ${rc} =    Execute Command    api-cli run module/${module_id}/get-configuration --data '{}'
    ...    return_rc=True
    Should Be Equal As Integers    ${rc}  0
    &{config} =    Evaluate    json.loads('''${output}''')    modules=json
    Should Be Equal    ${config.additional_domains}    ${{["extra.${HOST}"]}}

Check if mail refuses to start without the host manifest
    # OpenShip's mail setup prepares the engine and its compose.yaml: without
    # it configure-module must fail instead of starting half the mail stack.
    ${rc} =    Execute Command
    ...    api-cli run module/${module_id}/configure-module --data '{"host":"${HOST}","http2https":true,"lets_encrypt":false,"mail_enabled":true,"mail_manifest_path":"/var/lib/openship/mail/compose.yaml"}'
    ...    return_rc=True  return_stdout=False
    Should Not Be Equal As Integers    ${rc}    0

Check that a refused mail enable opens no public service
    Mail public service is closed

Check if mail can be toggled off again
    ${rc} =    Execute Command
    ...    api-cli run module/${module_id}/configure-module --data '{"host":"${HOST}","http2https":true,"lets_encrypt":false,"mail_enabled":false}'
    ...    return_rc=True  return_stdout=False
    Should Be Equal As Integers    ${rc}    0
    ${output}  ${rc} =    Execute Command    api-cli run module/${module_id}/get-configuration --data '{}'
    ...    return_rc=True
    Should Be Equal As Integers    ${rc}    0
    &{config} =    Evaluate    json.loads('''${output}''')    modules=json
    Should Not Be True    ${config.mail_enabled}
    Should Be Equal    ${config.mail_manifest_path}    /var/lib/openship/mail/compose.yaml

Check that mail off closes the public service
    Mail public service is closed

Check if the instance settings round trip
    # Non-default values, written to api.env and read back by get-configuration
    ${rc} =    Execute Command
    ...    api-cli run module/${module_id}/configure-module --data '{"host":"${HOST}","http2https":true,"lets_encrypt":false,"require_redis":false,"docker_build_driver":"cloud","allow_host_bind_mounts":true}'
    ...    return_rc=True  return_stdout=False
    Should Be Equal As Integers    ${rc}  0
    ${output}  ${rc} =    Execute Command    api-cli run module/${module_id}/get-configuration --data '{}'
    ...    return_rc=True
    Should Be Equal As Integers    ${rc}  0
    &{config} =    Evaluate    json.loads('''${output}''')    modules=json
    Should Not Be True    ${config.require_redis}
    Should Be Equal    ${config.docker_build_driver}    cloud
    Should Be True    ${config.allow_host_bind_mounts}
    ${api_env} =    Execute Command    runagent -m ${module_id} cat api.env
    Should Contain    ${api_env}    OPENSHIP_REQUIRE_REDIS=false
    Should Contain    ${api_env}    OPENSHIP_DOCKER_BUILD_DRIVER=cloud
    Should Contain    ${api_env}    OPENSHIP_ALLOW_HOST_BIND_MOUNTS=true

Check if a configure without the settings keeps them
    # An older UI sends no advanced field: the configured values must survive
    ${rc} =    Execute Command
    ...    api-cli run module/${module_id}/configure-module --data '{"host":"${HOST}","http2https":true,"lets_encrypt":false}'
    ...    return_rc=True  return_stdout=False
    Should Be Equal As Integers    ${rc}  0
    ${output}  ${rc} =    Execute Command    api-cli run module/${module_id}/get-configuration --data '{}'
    ...    return_rc=True
    Should Be Equal As Integers    ${rc}  0
    &{config} =    Evaluate    json.loads('''${output}''')    modules=json
    Should Not Be True    ${config.require_redis}
    Should Be Equal    ${config.docker_build_driver}    cloud
    Should Be True    ${config.allow_host_bind_mounts}

Check if the secrets are private
    Secrets are private
    ${output} =    Execute Command    runagent -m ${module_id} cat database.env
    Should Contain    ${output}    POSTGRES_USER=openship
    Should Contain    ${output}    POSTGRES_DB=openship
    Should Contain    ${output}    POSTGRES_PASSWORD=
    ${output} =    Execute Command    runagent -m ${module_id} cat openship.env
    Should Contain    ${output}    BETTER_AUTH_SECRET=
    Should Contain    ${output}    INTERNAL_TOKEN=

Check if the API is healthy
    Wait Until Keyword Succeeds    10 min    10 sec    API is healthy

Check if the dashboard answers through Traefik
    Wait Until Keyword Succeeds    10 min    10 sec    Dashboard answers through Traefik

Check if PostgreSQL has its database
    Wait Until Keyword Succeeds    5 min    10 sec    PostgreSQL has its database

Check if local hosting can be enabled
    ${rc} =    Execute Command
    ...    api-cli run module/${module_id}/configure-module --data '{"host":"${HOST}","http2https":true,"lets_encrypt":false,"enable_local_hosting":true}'
    ...    return_rc=True  return_stdout=False
    Should Be Equal As Integers    ${rc}  0
    ${output} =    Execute Command    runagent -m ${module_id} systemctl --user is-active podman.socket
    ...    return_rc=True
    Should Contain    ${output}    active
    ${rc} =    Execute Command    runagent -m ${module_id} podman exec api test -S /var/run/docker.sock
    ...    return_rc=True  return_stdout=False
    Should Be Equal As Integers    ${rc}  0

Check if local hosting can be disabled
    ${rc} =    Execute Command
    ...    api-cli run module/${module_id}/configure-module --data '{"host":"${HOST}","http2https":true,"lets_encrypt":false,"enable_local_hosting":false}'
    ...    return_rc=True  return_stdout=False
    Should Be Equal As Integers    ${rc}  0
    ${rc} =    Execute Command    runagent -m ${module_id} podman exec api test -S /var/run/docker.sock
    ...    return_rc=True  return_stdout=False
    Should Not Be Equal As Integers    ${rc}  0

Check if the backup carries the database
    # A marker table: after the restore it proves the dump was loaded.
    ${rc} =    Execute Command
    ...    runagent -m ${module_id} podman exec postgres-app psql -U openship -d openship -c "create table ns8_backup_probe (id int); insert into ns8_backup_probe values (42)"
    ...    return_rc=True  return_stdout=False
    Should Be Equal As Integers    ${rc}  0
    ${output}  ${rc} =    Execute Command    runagent -m ${module_id} grep '^INTERNAL_TOKEN=' openship.env
    ...    return_rc=True
    Should Be Equal As Integers    ${rc}  0
    Set Suite Variable    ${internal_token_line}    ${output}

Check if the NethServer backup saves the instance
    # The local WebDAV destination of the node
    ${output}  ${rc} =    Execute Command    api-cli run cluster/list-cluster-backup-endpoints
    ...    return_rc=True
    Should Be Equal As Integers    ${rc}  0
    ${url} =    Evaluate    json.loads($output)["endpoints"][0]["url"]    modules=json
    ${output}  ${rc} =    Execute Command    api-cli run cluster/add-backup-repository --data '{"name":"openship-test","provider":"cluster","url":"${url}","password":"","parameters":{}}'
    ...    return_rc=True
    Should Be Equal As Integers    ${rc}  0
    ${repository} =    Evaluate    json.loads($output)["id"]    modules=json
    Set Suite Variable    ${repository}
    ${output}  ${rc} =    Execute Command    api-cli run cluster/add-backup --data '{"name":"openship-test","repository":"${repository}","schedule":"daily","retention":1,"instances":["${module_id}"],"enabled":true}'
    ...    return_rc=True
    Should Be Equal As Integers    ${rc}  0
    ${backup_id} =    Evaluate    int($output)
    Set Suite Variable    ${backup_id}
    # module-backup runs module-dump-state, Restic, then module-cleanup-state
    ${rc} =    Execute Command    api-cli run cluster/run-backup --data '{"id":${backup_id}}'
    ...    return_rc=True  return_stdout=False
    Should Be Equal As Integers    ${rc}  0
    ${rc} =    Execute Command    runagent -m ${module_id} test -e openship.pg_dump
    ...    return_rc=True  return_stdout=False
    Should Not Be Equal As Integers    ${rc}  0
    ${uuid}  ${rc} =    Execute Command    runagent -m ${module_id} printenv MODULE_UUID
    ...    return_rc=True
    Should Be Equal As Integers    ${rc}  0
    Set Suite Variable    ${backup_path}    openship/${uuid.strip()}

Check if the instance restores from the backup
    # A new instance replaces the old one: the image is built again, then
    # the PostgreSQL dump and the secrets are restored
    ${output}  ${rc} =    Execute Command    api-cli run cluster/restore-module --data '{"repository":"${repository}","path":"${backup_path}","snapshot":"","node":1,"replace":true}'
    ...    return_rc=True
    Should Be Equal As Integers    ${rc}  0
    ${result} =    Evaluate    json.loads($output)    modules=json
    Should Not Be Equal    ${result}[module_id]    ${module_id}
    Set Suite Variable    ${module_id}    ${result}[module_id]

Check if the restored instance keeps its configuration
    ${output}  ${rc} =    Execute Command    api-cli run module/${module_id}/get-configuration --data '{}'
    ...    return_rc=True
    Should Be Equal As Integers    ${rc}  0
    &{config} =    Evaluate    json.loads('''${output}''')    modules=json
    Should Be Equal    ${config.host}    ${HOST}
    Should Be True    ${config.http2https}
    Should Be Equal    ${config.openship_public_url}    https://${HOST}
    Should Not Be True    ${config.require_redis}
    Should Be Equal    ${config.docker_build_driver}    cloud
    Should Be True    ${config.allow_host_bind_mounts}

Check if the restored instance keeps its secrets
    ${output}  ${rc} =    Execute Command    runagent -m ${module_id} grep '^INTERNAL_TOKEN=' openship.env
    ...    return_rc=True
    Should Be Equal As Integers    ${rc}  0
    Should Be Equal    ${output}    ${internal_token_line}
    Secrets are private

Check if the restored instance has the data of the backup
    Wait Until Keyword Succeeds    10 min    10 sec    API is healthy
    Wait Until Keyword Succeeds    10 min    10 sec    Dashboard answers through Traefik
    Wait Until Keyword Succeeds    5 min    10 sec    PostgreSQL has its database
    ${output}  ${rc} =    Execute Command    runagent -m ${module_id} podman exec postgres-app psql -U openship -d openship -tAc "select id from ns8_backup_probe"
    ...    return_rc=True
    Should Be Equal As Integers    ${rc}  0
    Should Be Equal As Integers    ${output.strip()}    42

Check if the test backup is removed
    ${rc} =    Execute Command    api-cli run cluster/remove-backup --data '{"id":${backup_id}}'
    ...    return_rc=True  return_stdout=False
    Should Be Equal As Integers    ${rc}  0
    ${rc} =    Execute Command    api-cli run cluster/remove-backup-repository --data '{"id":"${repository}"}'
    ...    return_rc=True  return_stdout=False
    Should Be Equal As Integers    ${rc}  0

Check if OpenShip is removed correctly
    ${rc} =    Execute Command    remove-module --no-preserve ${module_id}
    ...    return_rc=True  return_stdout=False
    Should Be Equal As Integers    ${rc}  0

Check that removal closes the mail public service
    ${rc} =    Execute Command    firewall-cmd --info-service=${module_id}
    ...    return_rc=True  return_stdout=False
    Should Not Be Equal As Integers    ${rc}    0
