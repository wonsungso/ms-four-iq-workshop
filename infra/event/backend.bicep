targetScope = 'resourceGroup'

param location string = 'swedencentral'
param operatorObjectId string
param participantObjectId string
param fabricAdminUpn string
param resourcePrefix string

module backend '../main.bicep' = {
  name: 'workshop-backend'
  params: {
    principalId: operatorObjectId
    location: location
    resourcePrefix: resourcePrefix
    fabricAdminUpn: fabricAdminUpn
    deployFabricCapacity: true
    deployWebIq: true
    llmModelCapacity: 200
  }
}

module participantRoles 'participant-roles.bicep' = if (participantObjectId != operatorObjectId) {
  name: 'participant-roles'
  params: {
    principalId: participantObjectId
    searchServiceName: backend.outputs.AZURE_SEARCH_SERVICE_NAME
    foundryAccountName: backend.outputs.AZURE_OPENAI_SERVICE_NAME
    foundryProjectName: last(split(backend.outputs.MICROSOFT_FOUNDRY_PROJECT_ID, '/'))
  }
}

output environment object = {
  AZURE_SUBSCRIPTION_ID: subscription().subscriptionId
  AZURE_RESOURCE_GROUP: resourceGroup().name
  AZURE_TENANT_ID: backend.outputs.AZURE_TENANT_ID
  AZURE_SEARCH_SERVICE_ENDPOINT: backend.outputs.AZURE_SEARCH_SERVICE_ENDPOINT
  AZURE_SEARCH_SERVICE_NAME: backend.outputs.AZURE_SEARCH_SERVICE_NAME
  AZURE_OPENAI_ENDPOINT: backend.outputs.AZURE_OPENAI_ENDPOINT
  AZURE_OPENAI_SERVICE_NAME: backend.outputs.AZURE_OPENAI_SERVICE_NAME
  AZURE_OPENAI_CHATGPT_DEPLOYMENT: backend.outputs.AZURE_OPENAI_CHATGPT_DEPLOYMENT
  AZURE_OPENAI_CHATGPT_MODEL_NAME: 'gpt-5.4'
  AZURE_OPENAI_EMBEDDING_DEPLOYMENT: backend.outputs.AZURE_OPENAI_EMBEDDING_DEPLOYMENT
  MICROSOFT_FOUNDRY_PROJECT_ENDPOINT: backend.outputs.MICROSOFT_FOUNDRY_PROJECT_ENDPOINT
  MICROSOFT_FOUNDRY_PROJECT_ID: backend.outputs.MICROSOFT_FOUNDRY_PROJECT_ID
  FABRIC_CAPACITY_ID: backend.outputs.FABRIC_CAPACITY_ID
  FABRIC_CAPACITY_NAME: backend.outputs.FABRIC_CAPACITY_NAME
  WEB_IQ_RESOURCE_ID: backend.outputs.WEB_IQ_RESOURCE_ID
  WEB_IQ_ACCOUNT_NAME: backend.outputs.WEB_IQ_ACCOUNT_NAME
}
