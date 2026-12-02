// Document Q&A - Azure infrastructure (pilot topology). Not deployed.
//
//   az group create -n rg-docqa -l australiaeast
//   az deployment group create -g rg-docqa -f infra/main.bicep -p infra/main.bicepparam
//
// See infra/README.md for the reasoning behind each choice.

targetScope = 'resourceGroup'

@description('Azure region for all resources.')
param location string = resourceGroup().location

@description('Short prefix used in resource names (lowercase letters and digits).')
@minLength(3)
@maxLength(10)
param prefix string = 'docqa'

@description('Container image tag to run, pushed to the registry created here (az acr build ...).')
param imageTag string = 'latest'

@description('Username for the single basic-login account.')
param authUsername string = 'admin'

@secure()
@description('Password for the basic-login account. Stored in Key Vault.')
param authPassword string

@secure()
@description('Secret used to sign session cookies. Stored in Key Vault.')
param sessionSecret string

@description('Optional: OpenAI-compatible endpoint for ANSWERER=llm. Empty keeps the app fully model-free.')
param llmBaseUrl string = ''

@description('Retention for application logs.')
param logRetentionDays int = 30

var suffix = uniqueString(resourceGroup().id)
var tags = {
  app: 'document-qa'
  environment: 'pilot'
}
var acrPullRoleId = '7f951dda-4ed3-4680-a7ca-43fe172d538d'
var kvSecretsUserRoleId = '4633458b-17de-408a-b874-0445c86b69e6'
var useLlm = !empty(llmBaseUrl)

// ---------------------------------------------------------------- identity
resource identity 'Microsoft.ManagedIdentity/userAssignedIdentities@2023-01-31' = {
  name: 'id-${prefix}-${suffix}'
  location: location
  tags: tags
}

// ---------------------------------------------------------------- logging
resource logs 'Microsoft.OperationalInsights/workspaces@2023-09-01' = {
  name: 'log-${prefix}-${suffix}'
  location: location
  tags: tags
  properties: {
    sku: { name: 'PerGB2018' }
    retentionInDays: logRetentionDays
  }
}

// ---------------------------------------------------------------- container registry
resource acr 'Microsoft.ContainerRegistry/registries@2023-07-01' = {
  name: 'cr${prefix}${suffix}'
  location: location
  tags: tags
  sku: { name: 'Basic' }
  properties: {
    adminUserEnabled: false // pulls use the managed identity, no registry passwords
  }
}

resource acrPull 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(acr.id, identity.id, acrPullRoleId)
  scope: acr
  properties: {
    principalId: identity.properties.principalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', acrPullRoleId)
  }
}

// ---------------------------------------------------------------- secrets
resource vault 'Microsoft.KeyVault/vaults@2023-07-01' = {
  name: 'kv-${prefix}-${take(suffix, 8)}'
  location: location
  tags: tags
  properties: {
    tenantId: subscription().tenantId
    sku: { family: 'A', name: 'standard' }
    enableRbacAuthorization: true
    enableSoftDelete: true
    softDeleteRetentionInDays: 30
    enablePurgeProtection: true
  }
}

resource authPasswordSecret 'Microsoft.KeyVault/vaults/secrets@2023-07-01' = {
  parent: vault
  name: 'auth-password'
  properties: { value: authPassword }
}

resource sessionSecretSecret 'Microsoft.KeyVault/vaults/secrets@2023-07-01' = {
  parent: vault
  name: 'session-secret'
  properties: { value: sessionSecret }
}

resource kvSecretsUser 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(vault.id, identity.id, kvSecretsUserRoleId)
  scope: vault
  properties: {
    principalId: identity.properties.principalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', kvSecretsUserRoleId)
  }
}

// ---------------------------------------------------------------- persistent storage (/data)
resource storage 'Microsoft.Storage/storageAccounts@2023-05-01' = {
  name: 'st${prefix}${take(suffix, 10)}' // storage names: max 24 characters
  location: location
  tags: tags
  kind: 'StorageV2'
  sku: { name: 'Standard_ZRS' } // survives a zone outage
  properties: {
    minimumTlsVersion: 'TLS1_2'
    supportsHttpsTrafficOnly: true
    allowBlobPublicAccess: false
    allowSharedKeyAccess: true // required by the Container Apps Azure Files mount
  }
}

resource fileService 'Microsoft.Storage/storageAccounts/fileServices@2023-05-01' = {
  parent: storage
  name: 'default'
  properties: {
    shareDeleteRetentionPolicy: { enabled: true, days: 14 } // undo an accidental share deletion
  }
}

resource dataShare 'Microsoft.Storage/storageAccounts/fileServices/shares@2023-05-01' = {
  parent: fileService
  name: 'docqa-data'
  properties: {
    shareQuota: 100
    enabledProtocols: 'SMB'
  }
}

// ---------------------------------------------------------------- container apps
resource env 'Microsoft.App/managedEnvironments@2024-03-01' = {
  name: 'cae-${prefix}-${suffix}'
  location: location
  tags: tags
  properties: {
    appLogsConfiguration: {
      destination: 'log-analytics'
      logAnalyticsConfiguration: {
        customerId: logs.properties.customerId
        sharedKey: logs.listKeys().primarySharedKey
      }
    }
    workloadProfiles: [
      { name: 'Consumption', workloadProfileType: 'Consumption' }
    ]
  }
}

resource envStorage 'Microsoft.App/managedEnvironments/storages@2024-03-01' = {
  parent: env
  name: 'docqa-data'
  properties: {
    azureFile: {
      accountName: storage.name
      accountKey: storage.listKeys().keys[0].value
      shareName: dataShare.name
      accessMode: 'ReadWrite'
    }
  }
}

var commonEnv = [
  { name: 'DATA_DIR', value: '/data' }
  // Azure Files is a network share: use SQLite's lock-based journal instead of WAL.
  { name: 'SQLITE_JOURNAL_MODE', value: 'DELETE' }
  { name: 'RETRIEVER', value: 'fts5' }
  { name: 'ANSWERER', value: useLlm ? 'llm' : 'extractive' }
  { name: 'LLM_BASE_URL', value: llmBaseUrl }
  { name: 'AUTH_USERNAME', value: authUsername }
  { name: 'AUTH_PASSWORD', secretRef: 'auth-password' }
  { name: 'SECRET_KEY', secretRef: 'session-secret' }
  { name: 'COOKIE_SECURE', value: 'true' }
  { name: 'LOG_LEVEL', value: 'INFO' }
]

var dataMount = [
  { volumeName: 'data', mountPath: '/data' }
]

resource app 'Microsoft.App/containerApps@2024-03-01' = {
  name: 'ca-${prefix}'
  location: location
  tags: tags
  identity: {
    type: 'UserAssigned'
    userAssignedIdentities: { '${identity.id}': {} }
  }
  properties: {
    environmentId: env.id
    workloadProfileName: 'Consumption'
    configuration: {
      activeRevisionsMode: 'Single'
      ingress: {
        external: true
        targetPort: 8000
        transport: 'http'
        allowInsecure: false
      }
      registries: [
        { server: acr.properties.loginServer, identity: identity.id }
      ]
      secrets: [
        { name: 'auth-password', keyVaultUrl: authPasswordSecret.properties.secretUri, identity: identity.id }
        { name: 'session-secret', keyVaultUrl: sessionSecretSecret.properties.secretUri, identity: identity.id }
      ]
    }
    template: {
      containers: [
        {
          name: 'api'
          image: '${acr.properties.loginServer}/docqa:${imageTag}'
          resources: { cpu: json('0.5'), memory: '1Gi' }
          env: commonEnv
          volumeMounts: dataMount
          probes: [
            {
              type: 'Readiness'
              httpGet: { path: '/api/health', port: 8000 }
              periodSeconds: 10
            }
            {
              type: 'Liveness'
              httpGet: { path: '/api/health', port: 8000 }
              periodSeconds: 30
              failureThreshold: 3
            }
          ]
        }
        {
          // Same image, different command: the background indexing worker.
          // Running it in the same replica as the API keeps one writer next to the
          // SQLite file; if it crashes, Container Apps restarts it and it resumes
          // the leased job.
          name: 'worker'
          image: '${acr.properties.loginServer}/docqa:${imageTag}'
          command: [ 'python', '-m', 'app.worker' ]
          resources: { cpu: json('0.5'), memory: '1Gi' }
          env: commonEnv
          volumeMounts: dataMount
        }
      ]
      volumes: [
        {
          name: 'data'
          storageType: 'AzureFile'
          storageName: envStorage.name
          // nobrl: SQLite's file locks are enforced on the host instead of over SMB, which is
          // safe only because exactly one replica uses the share (see scale below).
          mountOptions: 'nobrl,mfsymlinks,cache=none'
        }
      ]
      scale: {
        // Single replica by design for the SQLite pilot. See README for the scale-out path.
        minReplicas: 1
        maxReplicas: 1
      }
    }
  }
  dependsOn: [
    acrPull
    kvSecretsUser
  ]
}

output appUrl string = 'https://${app.properties.configuration.ingress.fqdn}'
output registryLoginServer string = acr.properties.loginServer
output keyVaultName string = vault.name
