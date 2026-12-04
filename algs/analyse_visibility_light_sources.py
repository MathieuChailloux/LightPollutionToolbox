"""
Model exported as python.
Name : analyse visibilité hors bati et végétation MNS
Group : Visibility Light Sources
With QGIS : 32215
"""

from os import path

from qgis.PyQt.QtCore import QCoreApplication
from qgis.core import (
    QgsProcessing,
    NULL,
    Qgis,
    QgsProcessingAlgorithm,
    QgsProcessingUtils,
    QgsProcessingMultiStepFeedback,
    QgsProcessingParameterEnum,
    QgsProcessingParameterNumber,
    QgsProcessingParameterRasterLayer,
    QgsProcessingParameterVectorDestination,
    QgsProcessingParameterRasterDestination,
    QgsProcessingParameterFeatureSource,
    QgsProcessingException
)
from ..qgis_lib import qgsUtils, qgsTreatments
from .light_points_viewshed import LightPointsViewshed


class AnalyseVisibilityLightSources(QgsProcessingAlgorithm):

    ALG_NAME = 'AnalyseVisibilityLightSources'
    
    VIEWSHED_INPUT = 'ViewshedInput'
    EXTENT_ZONE = 'ExtentZone'
    MASK_HEIGHT = 'MaskHeight'
    DIM_GRID = 'GridDiameter'
    TYPE_GRID = 'TypeOfGrid'
    RASTER_BATI_INPUT = 'RasterBatiInput'
    GRID_LAYER_INPUT = 'GridLayerInput'
    #LAST_BOUNDS = 'LastBounds'
    SLICED_RASTER_VIEWSHED = 'SlicedRasterViewshed'
    SLICED_RASTER_BATI = 'SlicedRasterBati'
    OUTPUT_NB_SRC_RASTER = 'OutputNbSrcRaster'
    OUTPUT_NB_SRC_VIS = 'OutputNbSrcVis'
    INPUT_TYPE = 'INPUT_TYPE'
    # Output style per input type, indexed like LightPointsViewshed.INPUT_TYPES
    INPUT_TYPE_QML = ['viewshed_grid_sources.qml', 'viewshed_grid_pixels.qml']
    
    
    def initAlgorithm(self, config=None):
        self.addParameter(QgsProcessingParameterFeatureSource(self.EXTENT_ZONE, self.tr('Extent zone'), [QgsProcessing.SourceType.TypeVectorPolygon], defaultValue=None, optional=True))
        self.addParameter(QgsProcessingParameterRasterLayer(self.VIEWSHED_INPUT, self.tr('Layer resulting from viewshed processing'), defaultValue=None))
        self.addParameter(QgsProcessingParameterEnum(self.INPUT_TYPE, self.tr('Input type of the viewshed'), [self.tr(t) for t in LightPointsViewshed.INPUT_TYPES], optional=True, defaultValue=0))
        self.addParameter(QgsProcessingParameterRasterLayer(self.RASTER_BATI_INPUT, self.tr('Raster bati'), defaultValue=None, optional=True))
        self.addParameter(QgsProcessingParameterNumber(self.MASK_HEIGHT, self.tr('Max. observer height, meters'), type=QgsProcessingParameterNumber.Type.Double, defaultValue=1))
        
        self.addParameter(QgsProcessingParameterFeatureSource(self.GRID_LAYER_INPUT, self.tr('Grid Layer'), [QgsProcessing.SourceType.TypeVectorPolygon], defaultValue=None, optional=True))
                
        self.addParameter(QgsProcessingParameterNumber(self.DIM_GRID, self.tr('Grid diameter if no grid layer, meters'), type=QgsProcessingParameterNumber.Type.Double, defaultValue=50))
        self.addParameter(QgsProcessingParameterEnum(self.TYPE_GRID, self.tr('Type of grid if no grid layer'), options=['Rectangle','Diamond','Hexagon'], allowMultiple=False, defaultValue=2))
        
        #self.addParameter(QgsProcessingParameterNumber(self.LAST_BOUNDS, self.tr('Bounds for the last class of symbology'), type=QgsProcessingParameterNumber.Type.Double, defaultValue=50))

        self.addParameter(QgsProcessingParameterRasterDestination(self.OUTPUT_NB_SRC_RASTER, self.tr('Output Raster Number of visible lights'), optional=True, createByDefault=False, defaultValue=None))
        self.addParameter(QgsProcessingParameterVectorDestination(self.OUTPUT_NB_SRC_VIS, self.tr('Output Number of visible lights per grid'), type=QgsProcessing.SourceType.TypeVectorAnyGeometry, createByDefault=True, defaultValue=None))
    
    def parseParams(self, parameters, context, feedback):
        self.inputExtent = qgsTreatments.parameterAsSourceLayer(self, parameters,self.EXTENT_ZONE,context,feedback=feedback)[1] 
        self.inputViewshed = self.parameterAsRasterLayer(parameters, self.VIEWSHED_INPUT, context)
        self.input_type = self.parameterAsEnum(parameters, self.INPUT_TYPE, context)
        self.inputRasterBati = self.parameterAsRasterLayer(parameters, self.RASTER_BATI_INPUT, context)
        self.inputGrid = qgsTreatments.parameterAsSourceLayer(self, parameters,self.GRID_LAYER_INPUT,context,feedback=feedback)[1] 
        self.outputbSrcRaster = self.parameterAsOutputLayer(parameters,self.OUTPUT_NB_SRC_RASTER, context)
        self.outputNbSrcVis = self.parameterAsOutputLayer(parameters,self.OUTPUT_NB_SRC_VIS, context)
    
    def processAlgorithm(self, parameters, context, model_feedback):
        # Nouveau dict a chaque execution : un attribut de classe garderait les sorties des executions precedentes
        self.results = {}
        # Use a multi-step feedback, so that individual child algorithm progress reports are adjusted for the
        # overall progress through the model
        step = 0
        feedback = QgsProcessingMultiStepFeedback(9, model_feedback)
        outputs = {}
        
        self.parseParams(parameters, context, feedback)  
        
        # Test projection des input sont bien en unité métrique
        if self.inputExtent is not None or self.inputExtent != NULL:
            qgsUtils.checkProjectionUnit(self.inputExtent)
        qgsUtils.checkProjectionUnit(self.inputViewshed)
        qgsUtils.checkProjectionUnit(self.inputRasterBati)
        if self.inputGrid is not None or self.inputGrid != NULL:
            qgsUtils.checkProjectionUnit(self.inputGrid)
              
        # Si emprise non présente
        if self.inputExtent is None or self.inputExtent == NULL:
            # Si grille non présente prendre l'emprise de la couche raster Viewshed
            if self.inputGrid is None or self.inputGrid == NULL:
                extent_zone = QgsProcessingUtils.generateTempFilename('extent_zone.gpkg')
                qgsTreatments.applyGetLayerExtent(self.inputViewshed, extent_zone, context=context,feedback=feedback)
                outputs[self.EXTENT_ZONE] = qgsUtils.loadVectorLayer(extent_zone)
                outputs[self.SLICED_RASTER_VIEWSHED] = self.inputViewshed # le raster n'est pas découpé
               
               # le raster bati est découpé pour avoir la même taille que le viewshed
                if self.inputRasterBati is not None:
                    outputs[self.SLICED_RASTER_BATI] = qgsTreatments.applyClipRasterByExtent(self.inputRasterBati, outputs[self.EXTENT_ZONE], QgsProcessing.TEMPORARY_OUTPUT, context=context,feedback=feedback)

                step+=2
                feedback.setCurrentStep(step)
                if feedback.isCanceled():
                    return {}
                    
             # Sinon prendre l'emprise de la grille
            else:
                # Découper le raster Viewshed selon une emprise (celle de la grille)
                outputs[self.SLICED_RASTER_VIEWSHED] = qgsTreatments.applyClipRasterByExtent(self.inputViewshed, self.inputGrid, QgsProcessing.TEMPORARY_OUTPUT, no_data=-999999999, context=context,feedback=feedback)
                outputs[self.EXTENT_ZONE] = self.inputGrid
                
                step+=1
                feedback.setCurrentStep(step)
                if feedback.isCanceled():
                    return {}
                
                # Découper le raster Bati selon une emprise (celle de la grille)
                if self.inputRasterBati is not None:
                    outputs[self.SLICED_RASTER_BATI] = qgsTreatments.applyClipRasterByExtent(self.inputRasterBati, self.inputGrid, QgsProcessing.TEMPORARY_OUTPUT, context=context,feedback=feedback)
                
                step+=1
                feedback.setCurrentStep(step)
                if feedback.isCanceled():
                    return {}
        else:
            # Découper le raster Viewshed selon une emprise
            outputs[self.SLICED_RASTER_VIEWSHED] = qgsTreatments.applyClipRasterByExtent(self.inputViewshed, self.inputExtent, QgsProcessing.TEMPORARY_OUTPUT, no_data=-999999999, context=context,feedback=feedback)
            outputs[self.EXTENT_ZONE] = self.inputExtent
            
            step+=1
            feedback.setCurrentStep(step)
            if feedback.isCanceled():
                return {}
                
            # Découper le raster Bati selon une emprise
            if self.inputRasterBati is not None:
                outputs[self.SLICED_RASTER_BATI] =  qgsTreatments.applyClipRasterByExtent(self.inputRasterBati, self.inputExtent, QgsProcessing.TEMPORARY_OUTPUT, context=context,feedback=feedback)
            
            step+=1
            feedback.setCurrentStep(step)
            if feedback.isCanceled():
                return {}

        if self.inputGrid is None or self.inputGrid == NULL:
            # Créer une grille
            # Ajoute +2 pour aligner le bon type de grille
            temp_path_grid = QgsProcessingUtils.generateTempFilename('temp_grid.gpkg')
            qgsTreatments.createGridLayer(outputs[self.EXTENT_ZONE], outputs[self.EXTENT_ZONE].crs(), parameters[self.DIM_GRID], temp_path_grid, gtype=parameters[self.TYPE_GRID]+2, context=context,feedback=feedback)
            outputs['GridTemp'] = qgsUtils.loadVectorLayer(temp_path_grid)
            
            step+=1
            feedback.setCurrentStep(step)
            if feedback.isCanceled():
                return {}
        else:
            # Sinon on prend la grille donnée en paramètre
            step+=1
            outputs['GridTemp'] = self.inputGrid
            
        # grille indexée  
        qgsTreatments.createSpatialIndex(outputs['GridTemp'], context=context,feedback=feedback)

        step+=1
        feedback.setCurrentStep(step)
        if feedback.isCanceled():
            return {}
            
        # Extraire la grille par localisation de l'emprise
        temp_path_grid_loc = QgsProcessingUtils.generateTempFilename('temp_grid_loc.gpkg')
        qgsTreatments.extractByLoc(outputs['GridTemp'], outputs[self.EXTENT_ZONE],temp_path_grid_loc, context=context,feedback=feedback)
        outputs['GridTempExtract'] = qgsUtils.loadVectorLayer(temp_path_grid_loc)
        
        step+=1
        feedback.setCurrentStep(step)
        if feedback.isCanceled():
            return {}

        rasterNbSrc = None
        if self.inputRasterBati is None:
            rasterNbSrc = outputs[self.SLICED_RASTER_VIEWSHED]
        else:
            # Calculatrice Raster enleve bati haut
            # Masque bati
            #Si hauteur > h_remplie  : 0 Sinon 1
            formula = '1*(logical_and(A<= '+str(parameters[self.MASK_HEIGHT])+', True))' #'1*(logical_and(A<= B, True))'
            outputs['RasterBatiFilterHeight'] = qgsTreatments.applyRasterCalcAB(outputs[self.SLICED_RASTER_BATI], None, QgsProcessing.TEMPORARY_OUTPUT, formula, nodata_val=None, context=context,feedback=feedback)
            
            step+=1
            feedback.setCurrentStep(step)
            if feedback.isCanceled():
                return {}

            # Remplir les cellules sans données
            outputs['FillCellsWithoutData'] = qgsTreatments.applyFillNoData(outputs['RasterBatiFilterHeight'], QgsProcessing.TEMPORARY_OUTPUT, context=context,feedback=feedback)

            step+=1
            feedback.setCurrentStep(step)
            if feedback.isCanceled():
                return {}

            # Mise à zéro du pixel sur bati supérieur à une certaine hauteur
            outputs['BatiWithHeightMask'] = qgsTreatments.applyRasterCalcAB(outputs[self.SLICED_RASTER_VIEWSHED], outputs['FillCellsWithoutData'], self.outputbSrcRaster, 'A*B',nodata_val=None, out_type=Qgis.DataType.Int16, context=context,feedback=feedback)
            rasterNbSrc = self.results[self.OUTPUT_NB_SRC_RASTER] = outputs['BatiWithHeightMask']

            step+=1
            feedback.setCurrentStep(step)
            if feedback.isCanceled():
                return {}

        # Statistiques de zone (moyenne)
        stats = [2,4] # Moyenne,Ecart-type
        self.results[self.OUTPUT_NB_SRC_VIS] = qgsTreatments.rasterZonalStats(outputs['GridTempExtract'], rasterNbSrc, self.outputNbSrcVis, prefix='_', stats=stats, context=context,feedback=feedback)

        step+=1
        feedback.setCurrentStep(9)
        if feedback.isCanceled():
            return {}
        
        #self.LAST_BOUNDS_VALUE = parameters[self.LAST_BOUNDS]
        
        return self.results

    def name(self):
        return 'AnalyseVisibilityLightSources'

    def displayName(self):
        return self.tr('Number sources of light visibility per grid')
        
    def tr(self, string):
        return QCoreApplication.translate(self.__class__.__name__, string)

    def group(self):
        return  self.tr('Light Pollution Indicators')

    def groupId(self):
        return 'lightPollutionIndicators'

    def createInstance(self):
        return AnalyseVisibilityLightSources()

    def postProcessAlgorithm(self,context,feedback):
        out_layer = QgsProcessingUtils.mapLayerFromString(self.results[self.OUTPUT_NB_SRC_VIS],context)
        if not out_layer:
            raise QgsProcessingException("No layer found for " + str(self.results[self.OUTPUT_NB_SRC_VIS]))

        qml_path = path.join(path.dirname(path.dirname(__file__)), 'assets', self.INPUT_TYPE_QML[self.input_type])
        msg, ok = out_layer.loadNamedStyle(qml_path)
        if not ok:
            feedback.reportError(f"Could not apply style {qml_path}: {msg}")
        out_layer.triggerRepaint()
        out_layer.emitStyleChanged()  # refresh the legend in the layer tree

        return self.results
